#!/usr/bin/env python3
"""Exercise source-carried buildbox runtime selection without a container daemon."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from reconstruction_common import show_file
from make_in_buildbox import command as native_make_command, host_command

ROOT = Path(__file__).resolve().parents[2]


# The runtime double handles the container API and maps mounted paths. Make,
# runner argument construction, lock acquisition and mirroring run unmodified.
def fake_buildbox_engine(root):
    root.mkdir(parents=True, exist_ok=True)
    engine = root / "fake-engine"
    engine.write_text(r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import sys

args = sys.argv[1:]
state_file = Path(__file__).with_name("containers.json")
log = Path(__file__).with_name("engine.jsonl")
with log.open("a") as f:
    print(json.dumps(args), file=f)
state = json.loads(state_file.read_text()) if state_file.exists() else {}
if args[0] == "build":
    if "--iidfile" in args:
        Path(args[args.index("--iidfile") + 1]).write_text("sha256:" + "b" * 64)
    sys.exit(0)
elif args[:2] == ["image", "inspect"]:
    if any(".RepoDigests" in arg for arg in args):
        print(os.environ.get("FIXTURE_REPLAY_DIGESTS",
              "other.example/base@sha256:" + "d" * 64 + "\n" + "mcr.microsoft.com/devcontainers/base@sha256:" + "a" * 64))
    else:
        print("fixture-image")
elif args[:2] == ["container", "inspect"]:
    sys.exit(0 if args[-1] in state else 1)
elif args[0] == "inspect":
    if args[-1] not in state:
        sys.exit(1)
    container = state[args[-1]]
    query = args[2]
    if ".Mounts" in query:
        for dest, (source, rw) in container["mounts"].items():
            print(f"{dest}={source}" + (f"={str(rw).lower()}" if ".RW" in query else ""))
    elif ".State.Running" in query:
        print("true")
    else:
        label = re.search(r'"([^"]+)"', query)
        print(container["labels"].get(label[1], "") if label else "fixture-image")
elif args[0] == "run":
    if "--rm" in args:
        print("fixture tool identities")
        print("iasl_path=/usr/bin/iasl")
        print("iasl_release=" + os.environ.get("FIXTURE_REPLAY_IASL_RELEASE", "20200925"))
        sys.exit(0)
    mounts, labels = {}, {}
    for i, arg in enumerate(args[:-1]):
        if arg == "-v":
            source, dest, *options = args[i + 1].split(":")
            mounts[dest] = [source, "ro" not in options]
        if arg == "--label":
            key, val = args[i + 1].split("=", 1)
            labels[key] = val
    state[args[args.index("--name") + 1]] = {"mounts": mounts, "labels": labels}
    state_file.write_text(json.dumps(state))
elif args[0] == "rm":
    state.pop(args[-1])
    state_file.write_text(json.dumps(state))
elif args[0] == "exec":
    i = 1
    workspace = None
    while args[i] in ("-e", "-w"):
        if args[i] == "-w":
            workspace = args[i + 1]
        i += 2
    mounts = state[args[i]]["mounts"]
    command = args[i + 1:]
    if command[:2] == ["bash", "-lc"]:
        command = command[4:]
    if command[:1] == ["env"] and "/build-infra/scripts/with_repo_lock.sh" in command:
        command = command[command.index("/build-infra/scripts/with_repo_lock.sh") + 1:]

    def mapped(path, writable=False):
        for dest, (source, rw) in sorted(mounts.items(), key=lambda item: -len(item[0])):
            if path == dest or path.startswith(dest + "/"):
                if writable and not rw:
                    sys.exit(f"read-only fixture mount for {path}")
                return Path(source) / path[len(dest):].lstrip("/")
        sys.exit(f"unmounted fixture path: {path}")

    if command[:2] == ["test", "-f"]:
        sys.exit(0 if mapped(workspace + "/" + command[2]).is_file() else 1)
    if command and Path(command[0]).name == "make" and "firmware-build" in command:
        values = dict(arg.split("=", 1) for arg in command if "=" in arg)
        cache = mapped(values["CCACHE_DIR"], writable=True)
        cache.mkdir(parents=True, exist_ok=True)
        count = cache / "fixture-compiles"
        count.write_text(str(1 + (int(count.read_text()) if count.exists() else 0)))
        raw = mapped(workspace) / "src/Build" / values["FIRMWARE_BOARD"] / (values["FIRMWARE_TARGET"] + "_GCC")
        raw.mkdir(parents=True, exist_ok=True)
        certs = values.get("SIGNING_CERT_SOURCE_DIR", "")
        if certs.startswith("/"):
            assert mapped(certs).is_dir(), certs
        (raw / "BuildOptions").write_text("fixture compiler options")
        (raw / "cix_flash_all.bin").write_text(values["ARTEFACT_MODE"] + "/" + values.get("ENABLE_FIRMWARE_FIXES", ""))
elif args[0] not in ("info", "version", "pull"):
    sys.exit(f"unexpected fixture runtime command: {args}")
''')
    engine.chmod(0o755)
    return engine


def configured_targets():
    """Cover checkpoints, compatibility branches and both active lines."""
    manifest = json.loads((ROOT / "config/refs-unofficial.json").read_text())
    return tuple(record["ref"] for record in manifest["refs"])


class BuildboxRuntimeTests(unittest.TestCase):
    def test_runtime_selection(self):
        # SOURCE_TEST_REF also permits exercising an exact candidate/rendered tree.
        refs = (os.environ["SOURCE_TEST_REF"],) if os.environ.get("SOURCE_TEST_REF") else configured_targets()
        cases = (
            ("docker works", 0, 0, "", "docker", "", "Darwin"),
            ("docker info fails", 1, 0, "", "podman", "falling back to podman", "Darwin"),
            ("docker absent", None, 0, "", "podman", "", "Darwin"),
            ("explicit docker", 1, 0, "docker", "docker", "", "Darwin"),
            ("explicit podman", 0, 0, "podman", "podman", "", "Darwin"),
            ("explicit skips probing", 0, 1, "podman", "podman", "", "Darwin"),
            ("both info fail", 1, 1, "", None, "None of the installed runtimes", "Darwin"),
            ("both absent", None, None, "", None, "Neither podman nor docker", "Darwin"),
            ("linux real docker", 0, 0, "", "docker", "", "Linux"),
            ("linux podman only", None, 0, "", "podman", "", "Linux"),
            ("linux docker info fails", 1, 0, "", "podman", "falling back to podman", "Linux"),
        )
        central_runner = (ROOT / "scripts/run_in_buildbox.sh").read_bytes()
        central_helper = (ROOT / "scripts/default_container_runtimes.sh").read_bytes()
        central_digest = hashlib.sha256(central_runner + b"\0" + central_helper).hexdigest()
        implementations = {central_digest: ('build', central_runner.decode(), central_helper)}
        for ref in refs:
            runner = show_file(ROOT, ref, "scripts/run_in_buildbox.sh")
            helper = show_file(ROOT, ref, "scripts/default_container_runtimes.sh")
            # Native sources carry a small delegator, tested separately below;
            # runtime selection stays in the central build-owned runner.
            if b'export EDK2_CIX_FIRMWARE_ROOT=' in runner and b'exec "$infra_root/scripts/run_in_buildbox.sh"' in runner:
                continue
            # Read every source; exercise each distinct complete helper pair.
            digest = hashlib.sha256(runner + b"\0" + helper).hexdigest()
            implementations.setdefault(digest, (ref, runner.decode(), helper))
        for digest, (ref, runner, helper_bytes) in implementations.items():
            functions = []
            for name in ("status", "resolve_container_runtime", "runtime"):
                match = re.search(r"^" + name + r"\(\) \{\n.*?^\}", runner, re.M | re.S)
                self.assertIsNotNone(match, name)
                functions.append(match.group())
            for label, docker, podman, explicit, expected, diagnostic, host_os in cases:
                with self.subTest(ref=ref, implementation=digest, case=label), tempfile.TemporaryDirectory(prefix="buildbox-runtime-") as directory:
                    work = Path(directory)
                    # Restrict PATH so a host Docker/Podman cannot affect the test.
                    for tool in ("bash", "cat", "grep"):
                        (work / tool).symlink_to(shutil.which(tool))
                    for name, info_status in (("docker", docker), ("podman", podman)):
                        if info_status is None:
                            continue
                        mock = work / name
                        mock.write_text(
                            "#!/bin/bash\n"
                            'case "$1" in\n'
                            f'  info) echo \'{{"Server":"{name} Engine"}}\'; exit {info_status} ;;\n'
                            '  version) echo \'{"Version":"test"}\' ;;\n'
                            f'  probe) printf "invoked:{name}:%s\\n" "$1" ;;\n'
                            '  *) exit 9 ;;\n'
                            'esac\n'
                        )
                        mock.chmod(0o755)
                    helper = work / "default_container_runtimes.sh"
                    helper.write_bytes(helper_bytes)
                    env = dict(os.environ, PATH=str(work), EDK2_CIX_HOST_OS=host_os,
                               EDK2_CIX_CONTAINER_RUNTIME=explicit, HELPER=str(helper))
                    script = (
                        'set -euo pipefail\n'
                        'container_runtime="${EDK2_CIX_CONTAINER_RUNTIME:-}"\n'
                        'default_runtime_helper="$HELPER"\n'
                        + "\n".join(functions)
                        + '\ncontainer_runtime="$(resolve_container_runtime)"\n'
                        + 'printf "%s\\n" "$container_runtime"\nruntime probe\n'
                    )
                    result = subprocess.run([shutil.which("bash"), "-c", script], env=env,
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0 if expected else 1, result.stderr)
                    if expected:
                        # Exact equality rejects logs, embedded newlines and whitespace.
                        self.assertEqual(result.stdout, f"{expected}\ninvoked:{expected}:probe\n")
                    else:
                        self.assertEqual(result.stdout, "")
                    if diagnostic:
                        self.assertIn(diagnostic, result.stderr)
                        self.assertTrue(result.stderr.startswith("[buildbox] "))
                    else:
                        self.assertEqual(result.stderr, "")


class HistoricalReplayRuntimeTests(unittest.TestCase):
    def test_retained_replay_maps_certificates_and_ccache_into_its_namespace(self):
        with tempfile.TemporaryDirectory(prefix='buildbox-replay-') as directory:
            root = Path(directory).resolve()
            source = root / 'firmware'
            ref = 'source/unofficial/edk2-stable202208'
            retained = ('.github/local/Makefile.local', 'scripts/run_in_buildbox.sh',
                        'scripts/with_repo_lock.sh', 'scripts/default_container_runtimes.sh')
            for relative in retained:
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(show_file(ROOT, ref, relative))
                if path.suffix == '.sh':
                    path.chmod(0o755)
            (source / 'Makefile').touch()
            (source / 'src').mkdir()
            (source / 'src/Makefile').touch()
            (source / 'validation').mkdir()
            (source / 'validation/expected-hashes.json').write_text('{}')
            # Stub the post-build semantic audit, which requires real AML.
            (source / 'scripts/audit_acpi_regression.py').touch()
            cache = root / 'cache with spaces' / 'buildbox-replay'
            replay = cache / 'replay/O6-1.3.1'
            (replay / 'certs').mkdir(parents=True)
            (replay / 'replay.env').write_text(
                'BUILD_DATE=2026-01-01\nSOURCE_DATE_EPOCH=1\nPM_CONFIG_SOURCE_DATE_EPOCH=1\n')
            engine = fake_buildbox_engine(root)
            env = {key: val for key, val in os.environ.items() if not key.startswith('EDK2_CIX_')}
            env.update(EDK2_CIX_CONTAINER_RUNTIME=str(engine),
                       EDK2_CIX_BUILDBOX_NAME_FILE=str(cache / 'buildbox-name'))
            result = subprocess.run([
                'make', '--no-print-directory', '-C', str(source), '-f', '.github/local/Makefile.local',
                '__deterministic-replay', 'FIRMWARE_BOARD=O6', 'FIRMWARE_TARGET=RELEASE',
                'FIRMWARE_DISTRO=bookworm', 'REPLAY_VERSION=1.3.1',
                f'DETERMINISTIC_REPLAY_ROOT={replay}', f'DETERMINISTIC_REPLAY_MOUNT_ROOT={cache}',
                'CCACHE_DIR=/hosttmp/ccache', 'CCACHE_WRAPPER_ROOT=/hosttmp/ccache-toolchain',
            ], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            name = (cache / 'buildbox-name').read_text().strip()
            state = json.loads(engine.with_name('containers.json').read_text())
            self.assertEqual(state[name]['mounts']['/hosttmp'], [str(cache), True])
            self.assertEqual((cache / 'ccache/fixture-compiles').read_text(), '1')
            commands = engine.with_name('engine.jsonl').read_text().splitlines()
            delegated, = [json.loads(line) for line in commands if '"firmware-build"' in line]
            self.assertIn('ARTEFACT_MODE=upstream', delegated)
            self.assertIn('SIGNING_CERT_SOURCE_DIR=/hosttmp/replay/O6-1.3.1/certs', delegated)
            for relative in retained:
                self.assertEqual((source / relative).read_bytes(), show_file(ROOT, ref, relative))


class FirmwareBuildboxDelegatorTests(unittest.TestCase):
    def test_native_source_delegates_with_workspace_and_arguments(self):
        ref = 'source/unofficial/1.3.2/edk2-stable202608'
        with tempfile.TemporaryDirectory(prefix='firmware-delegator-') as directory:
            root = Path(directory)
            firmware = root / 'firmware'
            infra = root / 'infra'
            for path in (firmware, infra):
                (path / 'scripts').mkdir(parents=True)
            runner = firmware / 'scripts/run_in_buildbox.sh'
            runner.write_bytes(show_file(ROOT, ref, 'scripts/run_in_buildbox.sh'))
            runner.chmod(0o755)
            target = infra / 'scripts/run_in_buildbox.sh'
            target.write_text('#!/bin/bash\nprintf "%s\\n" "$EDK2_CIX_FIRMWARE_ROOT" "$@"\n')
            target.chmod(0o755)
            result = subprocess.run([str(runner), 'probe', 'argument with spaces'],
                                    env={**os.environ, 'EDK2_CIX_BUILD_INFRA_ROOT': str(infra)},
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), [str(firmware.resolve()), 'probe', 'argument with spaces'])


class NativeMakeBridgeTests(unittest.TestCase):
    def test_host_variants_select_their_own_distro_and_map_workspace_paths(self):
        env = {'EDK2_CIX_FIRMWARE_ROOT': '/host/firmware',
               'EDK2_CIX_VARIANT_WORKSPACE': '/workspaces/firmware',
               'EDK2_CIX_BUILD_INFRA_ROOT': '/host/build',
               'MAKEFLAGS': '-j2 -- STMM=vendor SIGNING_CERT_SOURCE_DIR=/host/firmware/certs MAKE=/host/bridge'}
        argv, selected = host_command([
            'buildbox-firmware-stage', 'FIRMWARE_DISTRO=bookworm',
            'FIRMWARE_STAGE_ROOT=/host/firmware/.buildbox/staging/stage with spaces'], Path('/host/firmware'), env)
        self.assertEqual(selected['EDK2_CIX_BUILDBOX_IMAGE'], 'mcr.microsoft.com/devcontainers/base:bookworm')
        self.assertEqual(selected['EDK2_CIX_FIRMWARE_DISTRO'], 'bookworm')
        self.assertEqual(argv[0], '/host/build/scripts/run_in_buildbox.sh')
        self.assertEqual(argv[1], '/build-infra/scripts/make_in_buildbox.py')
        self.assertIn('SIGNING_CERT_SOURCE_DIR=/workspaces/firmware/certs', argv)
        self.assertIn('FIRMWARE_STAGE_ROOT=/workspaces/firmware/.buildbox/staging/stage with spaces', argv)
        self.assertNotIn('-j2', argv)
        self.assertNotIn('MAKE=/host/bridge', argv)

    def test_host_variants_preserve_explicit_image_and_host_make_choices(self):
        env = {'EDK2_CIX_FIRMWARE_ROOT': '/host/firmware',
               'EDK2_CIX_VARIANT_WORKSPACE': '/workspaces/firmware',
               'EDK2_CIX_BUILD_INFRA_ROOT': '/host/build',
               'EDK2_CIX_HOST_MAKE': '/tools/gmake',
               'EDK2_CIX_BUILDBOX_IMAGE_OVERRIDE': 'registry.example/pinned@sha256:123'}
        self.assertEqual(host_command(['__build-all-targz'], Path('/host/firmware'), env)[0],
                         ['/tools/gmake', '__build-all-targz'])
        _, selected = host_command(['buildbox-firmware-stage', 'FIRMWARE_DISTRO=trixie'],
                                   Path('/host/firmware'), env)
        self.assertEqual(selected['EDK2_CIX_BUILDBOX_IMAGE'], env['EDK2_CIX_BUILDBOX_IMAGE_OVERRIDE'])

    def test_host_cache_stats_filter_lifecycle_logs_without_source_helpers(self):
        with tempfile.TemporaryDirectory(prefix='host-variant-stats-') as directory:
            root = Path(directory)
            (root / 'scripts').mkdir()
            runner = root / 'scripts/run_in_buildbox.sh'
            runner.write_text('#!/bin/bash\nprintf "[buildbox] ready\\n{\\"cache_miss\\":3}\\n"\n')
            runner.chmod(0o755)
            env = {key: value for key, value in os.environ.items() if key != 'EDK2_CIX_IN_BUILDBOX'}
            env.update(EDK2_CIX_HOST_VARIANTS='1', EDK2_CIX_FIRMWARE_ROOT=str(root),
                       EDK2_CIX_BUILD_INFRA_ROOT=str(root), EDK2_CIX_VARIANT_WORKSPACE='/workspaces/firmware')
            argv = [sys.executable, str(ROOT / 'scripts/make_in_buildbox.py'),
                    'buildbox-ccache-stats', 'CCACHE_STATS_FORMAT=json']
            result = subprocess.run(argv, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'cache_miss': 3})

    def test_legacy_goals_keep_flags_and_variable_arguments_exact(self):
        args = ['-j2', 'buildbox-firmware-stage', 'CCACHE_DIR=/cache with spaces', 'STMM=vendor']
        self.assertEqual(native_make_command(args),
                         ['/usr/bin/make', '-j2', 'firmware-stage', *args[2:]])

    def test_legacy_json_stats_use_the_build_owned_helper(self):
        args = ['-C', 'firmware', 'buildbox-ccache-stats', 'CCACHE_STATS_FORMAT=json',
                'CCACHE_DIR=/cache with spaces', 'CCACHE_BIN=/tools/ccache']
        self.assertEqual(native_make_command(args), [
            sys.executable, str(ROOT / 'scripts/ccache_stats.py'),
            '--cache-dir', '/cache with spaces', '--ccache-bin', '/tools/ccache'])

    def test_recursive_make_never_runs_the_legacy_container_target(self):
        with tempfile.TemporaryDirectory(prefix='native-make-bridge-') as directory:
            root = Path(directory)
            (root / 'Makefile').write_text(
                'all:\n\t$(MAKE) --no-print-directory buildbox-firmware-stage\n'
                'firmware-stage:\n\t@printf native > result\n'
                'buildbox-firmware-stage:\n\t@exit 19\n')
            result = subprocess.run([
                'make', '--no-print-directory', 'all', f'MAKE={ROOT}/scripts/make_in_buildbox.py'],
                cwd=root, env={**os.environ, 'EDK2_CIX_IN_BUILDBOX': '1'}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / 'result').read_text(), 'native')

    def test_bridge_rejects_execution_outside_the_buildbox(self):
        env = {key: value for key, value in os.environ.items()
               if key not in {'EDK2_CIX_IN_BUILDBOX', 'EDK2_CIX_HOST_VARIANTS'}}
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/make_in_buildbox.py'), 'all'],
                                env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires the build-owned container runner', result.stderr)


class BuildboxLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="buildbox-locks-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "firmware"
        self.workspace.mkdir()
        (self.workspace / "scripts").mkdir()
        for name in ("with_repo_lock.sh", "repo_lock.py", "repo-lock.mk"):
            (self.workspace / "scripts" / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "scripts" / name, self.workspace / "scripts" / name)
        for name in ("src/Makefile", ".github/local/Makefile.local"):
            recipe = self.workspace / name
            recipe.parent.mkdir(parents=True, exist_ok=True)
            recipe.write_text("include $(REPO_ROOT)/scripts/repo-lock.mk\n")
        self.workspace_lock = self.workspace / ".buildbox/locks"
        self.cache_lock = self.root / "cache/locks"
        self.engine_marker = self.root / "engine-called"
        engine = self.root / "engine"
        engine.write_text('#!/bin/bash\nprintf called >> "$ENGINE_MARKER"\nexit 1\n')
        engine.chmod(0o755)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith("EDK2_CIX_")}
        self.env.update(EDK2_CIX_FIRMWARE_ROOT=str(self.workspace),
                        EDK2_CIX_BUILD_LOCK_ROOT=str(self.cache_lock),
                        EDK2_CIX_CONTAINER_RUNTIME=str(engine), ENGINE_MARKER=str(self.engine_marker))

    @contextmanager
    def hold(self, lock_root):
        ready = self.root / "ready"
        ready.unlink(missing_ok=True)
        process = subprocess.Popen([
            str(ROOT / 'scripts/with_repo_lock.sh'), 'bash', '-c',
            'printf ready > "$1"; read -r line', 'hold', str(ready)],
            env={**self.env, 'EDK2_CIX_BUILD_LOCK_ROOT': str(lock_root)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 3
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), 'lock holder did not become ready')
            yield
        finally:
            process.communicate('\n' if process.poll() is None else None, timeout=3)
            self.assertEqual(process.returncode, 0)

    def run_runner(self, **values):
        self.engine_marker.unlink(missing_ok=True)
        return subprocess.run([str(ROOT / 'scripts/run_in_buildbox.sh'), 'true'],
                              env={**self.env, **values}, capture_output=True, text=True, timeout=5)

    def test_private_stage_returns_directory_ownership_even_on_failure(self):
        (self.workspace / 'Makefile').touch()
        engine = fake_buildbox_engine(self.root)
        cache = self.root / 'cache'
        stage = self.workspace / 'dist/.orion-A1234567'
        stage.mkdir(parents=True)
        values = dict(EDK2_CIX_CONTAINER_RUNTIME=str(engine), FIRMWARE_CACHE_ROOT=str(cache),
                      EDK2_CIX_BUILD_LOCK_ROOT=str(cache / 'buildbox-source/locks'))
        result = self.run_runner(**values, ORION_STAGE_DIR=str(stage))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = [json.loads(line) for line in engine.with_name('engine.jsonl').read_text().splitlines()]
        build, = [args for args in calls if 'ORION_STAGE_DIR=/workspaces/firmware/dist/.orion-A1234567' in args]
        script = build[build.index('-lc') + 1]
        self.assertIn('trap restore_stage_owner EXIT', script)
        if sys.platform.startswith('linux'):
            for status in (0, 17):
                # Reuse the container EXIT handler without the log mirroring or container lock.
                path = stage / str(status)
                path.mkdir()
                (path / 'link').symlink_to(self.root)
                run = subprocess.run(['bash', '-c', script.split('mirror_stdout=')[0] + f'exit {status}'],
                                     env={**os.environ, 'ORION_STAGE_DIR': str(stage)})
                self.assertEqual(run.returncode, status)
                self.assertTrue((path / 'link').is_symlink())
        outside = self.root / stage.name
        outside.mkdir()
        result = self.run_runner(**values, ORION_STAGE_DIR=str(outside))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid private staging directory', result.stderr)

    def test_runner_mounts_git_objects_read_only_and_replaces_mismatched_containers(self):
        (self.workspace / 'Makefile').touch()
        common = self.root / 'external git'
        alternate = self.root / 'external objects'
        subprocess.run(['git', 'init', '-q', '--separate-git-dir', str(common), str(self.workspace)], check=True)
        alternate.mkdir()
        (alternate / 'info').mkdir()
        (alternate / 'pack').mkdir()
        (common / 'objects/info/alternates').write_text(str(alternate.resolve()) + '\n')
        engine = fake_buildbox_engine(self.root)
        cache = self.root / 'persistent cache'
        values = dict(EDK2_CIX_CONTAINER_RUNTIME=str(engine), FIRMWARE_CACHE_ROOT=str(cache),
                      EDK2_CIX_BUILD_LOCK_ROOT=str(cache / 'buildbox-source/locks'))
        result = self.run_runner(**values)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        source_cache = cache / 'buildbox-source'
        name = (source_cache / 'buildbox-name').read_text().strip()
        state_file = engine.with_name('containers.json')

        def check_mounts():
            state = json.loads(state_file.read_text())
            mounts = state[name]['mounts']
            self.assertEqual(mounts['/hosttmp'], [str(source_cache.resolve()), True])
            for path in (common, alternate):
                self.assertEqual(mounts[str(path.resolve())], [str(path.resolve()), False])
            return state

        for dest, changed in ((str(alternate.resolve()), [str(alternate.resolve()), True]),
                              ('/hosttmp', [str(self.workspace.resolve()), True])):
            with self.subTest(dest=dest):
                state = check_mounts()
                state[name]['mounts'][dest] = changed
                state_file.write_text(json.dumps(state))
                result = self.run_runner(**values)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('Recreating', result.stdout)
                check_mounts()

    def test_runner_rejects_unsafe_or_colliding_mounts_before_starting_runtime(self):
        for dest, diagnostic in (('/hostcache', 'Conflicting bind mounts'),
                                 ('relative', 'Unsafe bind mount path'),
                                 ('/ambiguous:mount', 'Unsafe bind mount path')):
            with self.subTest(dest=dest):
                result = self.run_runner(EDK2_CIX_CONTAINER_TMPDIR=dest,
                                         FIRMWARE_CACHE_ROOT=str(self.root / 'cache'),
                                         EDK2_CIX_HOST_OUTPUT_ROOT=str(self.root / 'reports'))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)
                self.assertFalse(self.engine_marker.exists())

    def test_build_caller_honours_an_existing_direct_worktree_lock(self):
        with self.hold(self.workspace_lock):
            result = self.run_runner()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Another build-related command', result.stderr)
        self.assertFalse(self.engine_marker.exists())

    def test_different_workspaces_still_honour_the_shared_cache_lock(self):
        with self.hold(self.cache_lock):
            result = self.run_runner()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Another build-related command', result.stderr)
        self.assertFalse(self.engine_marker.exists())
        self.assertFalse((self.workspace_lock / 'repo-build.lock.d').exists())

    def test_unrelated_workspace_lock_does_not_block_a_build(self):
        with self.hold(self.root / 'unrelated/.buildbox/locks'):
            result = self.run_runner()
        self.assertTrue(self.engine_marker.exists(), result.stderr)

    def test_a_foreign_repository_lock_does_not_bypass_the_workspace_lock(self):
        foreign = self.root / 'other-checkout/locks'
        foreign.mkdir(parents=True)
        with self.hold(self.workspace_lock):
            result = self.run_runner(EDK2_CIX_REPO_LOCK_HELD='1', EDK2_CIX_REPO_LOCK_ROOT=str(foreign))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Another build-related command', result.stderr)
        self.assertFalse(self.engine_marker.exists())

    def test_direct_worktree_caller_does_not_acquire_its_held_lock_twice(self):
        result = subprocess.run([
            str(ROOT / 'scripts/with_repo_lock.sh'), str(ROOT / 'scripts/run_in_buildbox.sh'), 'true'],
            env={**self.env, 'EDK2_CIX_BUILDBOX_LOCK_ROOT': str(self.cache_lock),
                 'EDK2_CIX_BUILD_LOCK_ROOT': str(self.workspace_lock) + '/.'},
            capture_output=True, text=True, timeout=5)
        # The deliberately failing engine proves that both lock gates were passed.
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.engine_marker.exists(), result.stderr)
        self.assertNotIn('Another build-related command', result.stderr)

    def test_cache_lock_cannot_wait_in_reverse_order(self):
        with self.hold(self.workspace_lock):
            result = subprocess.run([
                str(ROOT / 'scripts/with_repo_lock.sh'), str(ROOT / 'scripts/run_in_buildbox.sh'), 'true'],
                env={**self.env, 'EDK2_CIX_BUILD_LOCK_WAIT': '1'},
                capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Another build-related command', result.stderr)
        self.assertFalse(self.engine_marker.exists())

    def test_unmigrated_historical_workspace_is_rejected_before_runtime(self):
        old = "f61a44fdcc98b9a1c2f58a879e42b7aa4cfcbe27"
        (self.workspace / "scripts/with_repo_lock.sh").write_bytes(
            show_file(ROOT, old, "scripts/with_repo_lock.sh"))
        result = self.run_runner(EDK2_CIX_WORKSPACE_LOCK_HELD='1',
                                 EDK2_CIX_BUILDBOX_LOCK_HELD='1', EDK2_CIX_REPO_LOCK_HELD='1')
        self.assertIn('no compatible lock protocol', result.stderr)
        self.assertFalse(self.engine_marker.exists())

    def test_iasl_cache_and_path_follow_source_recipe_and_dependency_profile(self):
        (self.workspace / 'Makefile').touch()
        engine = fake_buildbox_engine(self.root)
        log = engine.with_name('engine.jsonl')
        # Keep exercising the bare-PATH preimage after the maintained
        # checkpoint gains its own resolver.
        historical = '950cad42a2da5eae0b4515e01e611e3c51075e93'
        migrated = 'source/unofficial/1.2.1/edk2-stable202302'
        modern = 'source/unofficial/1.3.1/edk2-stable202611'
        argument = 'argument with spaces and $ punctuation'

        def delegate(profile):
            log.unlink(missing_ok=True)
            result = subprocess.run([
                str(ROOT / 'scripts/run_in_buildbox.sh'), '--dep-profile', profile, 'true', argument,
            ], env={**self.env, 'EDK2_CIX_CONTAINER_RUNTIME': str(engine)},
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            delegated, = [call for call in calls if 'EDK2_CIX_BUILD_LOCK_NAME=repo-build-delegated' in call]
            return delegated

        baseline = delegate('firmware')
        self.assertTrue(baseline[baseline.index('-lc') + 1].startswith(
            '\nset -euo pipefail\nmirror_stdout=/proc/1/fd/1\n'))
        recipe = self.workspace / 'src/Makefile'
        for ref in (modern, migrated):
            recipe.write_bytes(show_file(ROOT, ref, 'src/Makefile'))
            self.assertIn(b'IASL_RESOLVER :=', recipe.read_bytes())
            for profile in ('firmware', 'packaging'):
                with self.subTest(ref=ref, profile=profile):
                    self.assertEqual(delegate(profile), baseline)
        recipe.write_bytes(show_file(ROOT, historical, 'src/Makefile'))
        self.assertEqual(delegate('replay'), baseline)
        for profile in ('firmware', 'packaging'):
            with self.subTest(profile=profile):
                delegated = delegate(profile)
                script = delegated[delegated.index('-lc') + 1]
                self.assertEqual(delegated[-2:], ['true', argument])
                self.assertIn('EDK2_CIX_ACPICA_CACHE_ROOT=/hosttmp/acpica', delegated)
                self.assertIn('/build-infra/scripts/ensure_iasl.sh --print-path', script)

    def test_policy_firmware_matrix_has_the_verified_workspace_protocol(self):
        from ci.firmware_ci_matrix import qualification_releases
        from reconstruction_common import release_entry

        bases, radxa = qualification_releases(json.loads((ROOT / 'config/policies.json').read_text()))
        for base in bases:
            for release in radxa:
                target = f'edk2-{base}/radxa-{release}/unofficial'
                with self.subTest(target=target):
                    _, entry = release_entry(ROOT, target, require=True)
                    ref = entry['source_ref']
                    for path in ('scripts/with_repo_lock.sh', 'scripts/repo_lock.py', 'scripts/repo-lock.mk',
                                 'src/Makefile', '.github/local/Makefile.local'):
                        (self.workspace / path).write_bytes(show_file(ROOT, ref, path))
                    result = subprocess.run([str(ROOT / 'scripts/run_in_buildbox.sh'), '--check-workspace'],
                                            env=self.env, capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(self.engine_marker.exists())

    def native_make(self, ref):
        recipe = self.workspace / "src/Makefile"
        source = show_file(ROOT, ref, "src/Makefile")
        if b"scripts/orion-options.mk" in source:
            fragment = "scripts/orion-options.mk"
            (self.workspace / fragment).write_bytes(show_file(ROOT, ref, fragment))
        for name in ("selection.mk", "payload.mk"):
            fragment = f"src/stmm-integration-v1/{name}"
            if fragment.encode() in source or f"include stmm-integration-v1/{name}".encode() in source:
                path = self.workspace / fragment
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(show_file(ROOT, ref, fragment))
        recipe.write_bytes(source + (
            b'\n.PHONY: lock-probe lock-probe-inner\n'
            b'lock-probe:\n\t@$(LOCKED_MAKE) lock-probe-inner\n'
            b'lock-probe-inner:\n\t@$(ENSURE_REPO_LOCK)\n'
            b'\t@printf entered > "$(MARKER)"\n'
            b'\t@if [ "$(HOLD)" = 1 ]; then read -r line; fi\n'
        ))
        return [shutil.which("gmake") or shutil.which("make"), "--no-print-directory",
                "-C", str(recipe.parent), "lock-probe"]

    def wait_marker(self, path, process):
        until = time.monotonic() + 8
        while not path.exists() and process.poll() is None and time.monotonic() < until:
            time.sleep(.01)
        self.assertTrue(path.exists(), str(path))

    def test_migrated_retained_make_and_runner_exclude_each_other(self):
        from reconstruction_common import NATIVE_STMM_CHECKPOINT_REF
        for ref in (NATIVE_STMM_CHECKPOINT_REF,
                    'source/unofficial/1.2.4/edk2-stable202208',
                    'source/unofficial/1.2.4/edk2-stable202608'):
            with self.subTest(ref=ref):
                self.check_retained_contention(ref)

    def check_retained_contention(self, ref):
        make = self.native_make(ref)
        # The probe is routed through the real retained Makefile's recursive
        # $(LOCKED_MAKE) and recipe-level $(ENSURE_REPO_LOCK).
        native = self.root / "native-entered"
        flags = dict(self.env, EDK2_CIX_WORKSPACE_LOCK_HELD='1',
                     EDK2_CIX_REPO_LOCK_HELD='1', EDK2_CIX_LOCK_FDS='991')
        runner = [str(ROOT / "scripts/run_in_buildbox.sh"), "true"]
        engine = Path(self.env['EDK2_CIX_CONTAINER_RUNTIME'])
        engine.write_text('#!/bin/bash\ntouch "$ENGINE_MARKER"\nread -r line\nexit 7\n')
        for holder, contender, marker, blocked in (
                (make + [f"MARKER={native}", "HOLD=1"], runner, native, self.engine_marker),
                (runner, make + [f"MARKER={native}"], self.engine_marker, native)):
            for path in (marker, blocked):
                path.unlink(missing_ok=True)
            proc = subprocess.Popen(holder, env=flags, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.wait_marker(marker, proc)
                result = subprocess.run(contender, env=flags, input='\n',
                                        capture_output=True, text=True, timeout=8)
                self.assertIn('Another build-related command', result.stderr)
                self.assertFalse(blocked.exists())
            finally:
                proc.communicate('\n' if proc.poll() is None else None, timeout=8)
        native.unlink(missing_ok=True)
        with self.hold(self.workspace_lock):
            result = subprocess.run([str(ROOT / 'scripts/with_repo_lock.sh'),
                                     *make, f'MARKER={native}'], input='\n',
                                    env={**flags, 'EDK2_CIX_BUILD_LOCK_WAIT': '1'},
                                    capture_output=True, text=True, timeout=8)
        self.assertIn('Another build-related command', result.stderr)
        self.assertFalse(native.exists())


if __name__ == "__main__":
    unittest.main()
