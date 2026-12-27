#!/usr/bin/env python3
"""Regression checks for build-branch GitHub Actions portability."""

import json
import os
from pathlib import Path
import re
import subprocess
import unittest
from unittest.mock import patch

from ci.classify_firmware_ci import CONTROLLER, classify, firmware_workflow


REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_WORKFLOWS = (
    "build-branch-ci.yaml",
    "deterministic-replay.yaml",
    "manual-firmware-build.yaml",
    "secure-boot-audit.yaml",
    "supported-firmware.yaml",
    "upstream-versions.yaml",
)


class GitHubWorkflowTests(unittest.TestCase):
    def test_qualification_dispatch_jobs_bind_checkout_and_workflow_sha(self) -> None:
        for name, jobs in (("supported-firmware.yaml", 6), ("deterministic-replay.yaml", 2)):
            with self.subTest(workflow=name):
                workflow = (REPO_ROOT / ".github/workflows" / name).read_text()
                self.assertIn("WORKFLOW_SHA: ${{ github.workflow_sha }}", workflow)
                guarded_checkout = re.compile(
                    r'uses: actions/checkout@v7\n\s+timeout-minutes: 6\n\s+env:\n'
                    r"\s+GIT_HTTP_LOW_SPEED_LIMIT: '1024'\n\s+GIT_HTTP_LOW_SPEED_TIME: '60'\n\s+with:\n"
                    r'\s+ref: \$\{\{ github.sha \}\}\n\s+fetch-depth: [01]\n'
                    r'\s+- name: Require the exact dispatch harness\n'
                    r"\s+if: \$\{\{ github.event_name == 'workflow_dispatch' \}\}\n"
                    r'\s+run: bash scripts/ci/check_qualification_harness.sh'
                )
                self.assertEqual(len(guarded_checkout.findall(workflow)), jobs)

    def test_retry_uploads_have_immutable_per_attempt_names(self) -> None:
        for name in ("supported-firmware.yaml", "deterministic-replay.yaml"):
            workflow = (REPO_ROOT / ".github/workflows" / name).read_text()
            uploads = workflow.split("uses: actions/upload-artifact@v7")[1:]
            self.assertTrue(uploads)
            for upload in uploads:
                self.assertRegex(upload.split("\n      - name:", 1)[0],
                                 r"(?m)^          name: (?:>-\n            )?.+-\$\{\{ github.run_attempt \}\}$")

    def test_dispatch_harness_guard_rejects_moved_branch_or_workflow(self) -> None:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
        other = "0" * 40
        staging = f"qualification/orion-160-{head}/harness"
        for event, workflow, branch, status in (
            (head, head, staging, 0),
            (head, head, "build", 0),
            (head, other, staging, 2),
            (other, other, staging, 2),
            (head, head, f"qualification/orion-160-{other}/harness", 2),
        ):
            with self.subTest(event=event, workflow=workflow, branch=branch):
                result = subprocess.run(
                    ["bash", "scripts/ci/check_qualification_harness.sh"], cwd=REPO_ROOT,
                    env={**os.environ, "GITHUB_SHA": event, "WORKFLOW_SHA": workflow, "GITHUB_REF_NAME": branch},
                    capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, status, result.stderr)

    def test_docs_runtime_and_modules_are_pinned_together(self) -> None:
        workflow = (REPO_ROOT / ".github/workflows/build-docs.yaml").read_text()
        container = (REPO_ROOT / "docs/scripts/docs-workflow.Dockerfile").read_text()
        pin = r"nixpkgs=github:NixOS/nixpkgs/([0-9a-f]{40})"
        self.assertEqual(re.findall(pin, workflow), re.findall(pin, container))
        self.assertEqual(len(re.findall(pin, workflow)), 1)
        lock = json.loads((REPO_ROOT / "docs/devenv.lock").read_text())["nodes"]["devenv"]
        version = lock["original"]["ref"]
        self.assertRegex(version, r"^v\d+\.\d+\.\d+$")
        self.assertIn(f"github:cachix/devenv/{version}?dir=src/modules", (REPO_ROOT / "docs/devenv.yaml").read_text())
        self.assertIn(f"devenv.latestVersion:string {version[1:]}", (REPO_ROOT / "docs/scripts/run_docs_build.sh").read_text())

    def test_supported_matrix_uses_the_public_build_and_is_a_required_gate(self) -> None:
        workflow = (REPO_ROOT / ".github/workflows/supported-firmware.yaml").read_text()
        gate = (REPO_ROOT / ".github/workflows/build-branch-ci.yaml").read_text()
        self.assertIn("python3 scripts/ci/firmware_ci_matrix.py", workflow)
        self.assertIn("fromJSON(needs.matrix.outputs.builds)", workflow)
        self.assertIn("make build \\", workflow)
        self.assertIn('RELEASE="${RELEASE}"', workflow)
        self.assertIn("CIX_RELEASE= \\", workflow)
        self.assertNotIn('make -C "${FIRMWARE_WORKTREE}"', workflow)
        self.assertIn("set -euo pipefail", workflow)
        self.assertIn("- supported-source", gate)
        self.assertIn('[[ "${SUPPORTED_SOURCE_RESULT}" == success ]]', gate)

    def test_supported_workflow_builds_a_source_signed_1_2_4_image(self) -> None:
        workflow = (REPO_ROOT / ".github/workflows/supported-firmware.yaml").read_text()
        job = workflow.split("\n  cix-signed-1-2-4:\n", 1)[1]
        self.assertIn("track: ${{ fromJSON(needs.matrix.outputs.controls) }}", job)
        self.assertIn("['baseline_edk2_release']", job)
        self.assertIn("['current_edk2_release']", job)
        self.assertIn('release="edk2-${edk2_release}/radxa-1.2.4/unofficial"', job)
        self.assertIn("CIX_RELEASE=1.2", job)
        self.assertIn("scripts/ci/validate_firmware_ci_artifact.py", job)
        self.assertIn('--board O6 --fixes true --experimental false --cix-signed', job)
        ordinary, signed = workflow.split("\n  firmware:\n", 1)[1].split("\n  cix-signed-1-2-4:\n", 1)
        for build_job in (ordinary, signed):
            self.assertIn("if-no-files-found: error", build_job)
        signed_stmm = workflow.split("\n  source-built-stmm:\n", 1)[1].split("\n  qualify-preboot:\n", 1)[0]
        selection = workflow.split("\n  qualify-preboot:\n", 1)[1].split("\n  qualify-loader:\n", 1)[0]
        self.assertIn("scripts/ci/check_orion_network_inventory.py", selection)
        self.assertIn("scripts/ci/check_orion_network_inventory.py", ordinary)
        self.assertIn("qualification/orion-160-${GITHUB_SHA}/harness", selection)
        self.assertEqual(re.findall(r"(?m)^ +path: (.+)$", selection), ['${{ runner.temp }}/preboot/*.json'])
        normal, enlarged = ordinary.split("- name: Check genuine primary DEBUG size", 1)
        enlarged, ext4 = enlarged.split("- name: Compare the packaged ext4 driver", 1)
        ext4, acpi = ext4.split("- name: Compare ACPI-only firmware", 1)
        self.assertIn("inputs.acpi_only_qualification", acpi)
        self.assertIn("ENABLE_DEVICETREE=false", acpi)
        self.assertIn('--installed "$media" --acpi-only', acpi)
        self.assertIn("-m ci.qualify_orion_description", acpi)
        self.assertIn('--control dist/build --candidate "$output/build"', acpi)
        self.assertNotIn("DEBUG_ALLOW_LARGE_IMAGE", acpi)
        self.assertIn('inputs.ext4_qualification', ext4)
        self.assertIn('for fixes in false true', workflow)
        self.assertNotIn('matrix.firmware_fixes &&', ext4)
        self.assertIn('ENABLE_FIRMWARE_FIXES: ${{ matrix.firmware_fixes }}', ext4)
        self.assertIn('ENABLE_FIRMWARE_FIXES="$ENABLE_FIRMWARE_FIXES"', ext4)
        self.assertIn('--fixes "$ENABLE_FIRMWARE_FIXES"', ext4)
        self.assertIn('ENABLE_EXT4=true FIRMWARE_TARGET=RELEASE', ext4)
        self.assertNotIn('DEBUG_ALLOW_LARGE_IMAGE', ext4)
        self.assertNotIn("matrix.board == 'O6'", ext4)
        self.assertIn('--installed "$media" --ext4', ext4)
        self.assertIn('scripts/ci/qualify_ext4.py --control dist/build', ext4)
        self.assertIn('FIRMWARE_TARGET=DEBUG DEBUG_ALLOW_LARGE_IMAGE=1', enlarged)
        self.assertIn('--adaptive-debug', enlarged)
        self.assertIn('--receipt "$evidence/firmware-debug.json"', enlarged)
        self.assertNotIn("matrix.board == 'O6'", enlarged)
        self.assertNotIn("if make install", enlarged)
        for build_job in (normal, enlarged, ext4, acpi, signed, signed_stmm, selection):
            self.assertEqual(build_job.count("CI_FIRMWARE_EVIDENCE=1"), 1)
        self.assertEqual(workflow.count("dist/**/firmware-build-source.json"), 2)

    def test_preboot_scope_is_staged_with_native_checks(self):
        workflow = (REPO_ROOT / ".github/workflows/supported-firmware.yaml").read_text()
        guard = workflow.split('if [[ "${PREBOOT_QUALIFICATION}" == true ]]; then', 1)[1].split('\n          fi', 1)[0]
        self.assertIn('qualification/orion-160-${GITHUB_SHA}/harness', guard)
        self.assertIn('test -z "${EDK2_SHARD}${BUILD_KEYS}${SECURE_WORLD_CASES}${SECURE_WORLD_RECEIVER}"', guard)
        for flag in ('SOURCE_QUALITY_ONLY', 'LOADER_QUALIFICATION', 'SFH_QUALIFICATION'):
            self.assertIn('${' + flag + '}" != true', guard)
        self.assertEqual(workflow.count('!inputs.preboot_qualification'), 2)
        native = workflow.split('\n  staged-source-quality:\n', 1)[1].split('\n  source-built-stmm:', 1)[0]
        self.assertNotIn('preboot_qualification', native)
        self.assertIn('needs: [matrix, staged-source-tests]', native)
        self.assertIn('needs.staged-source-tests.result', native)
        self.assertIn('run: test "$TEST_OUTCOME" = success', native)

    def test_loader_qualification_is_staged_and_receipt_only(self):
        workflow = (REPO_ROOT / ".github/workflows/supported-firmware.yaml").read_text()
        job = workflow.split("\n  qualify-loader:\n", 1)[1].split("\n  qualify-sfh:\n", 1)[0]
        self.assertIn('qualification/orion-160-${GITHUB_SHA}/harness', job)
        self.assertIn('DEBUG_PRINT_ERROR_LEVEL=0x00000400', job)
        self.assertIn('--diagnostic bm', job)
        self.assertIn('CIX_RELEASE=1.2', job)
        self.assertIn('.bl33_fd_bytes <= 2097152', job)
        self.assertEqual(re.findall(r"(?m)^ +path: (.+)$", job), ['${{ runner.temp }}/loader.json'])

    def test_sfh_qualification_requires_bound_image_evidence_and_uploads_only_the_receipt(self) -> None:
        workflow = (REPO_ROOT / ".github/workflows/supported-firmware.yaml").read_text()
        sfh, _ = re.split(r"\n  [\w-]+:\n", workflow.split("\n  qualify-sfh:\n", 1)[1], maxsplit=1)
        run, upload = sfh.split("      - name: Upload qualification receipt only", 1)
        self.assertIn("make build CI_FIRMWARE_EVIDENCE=1", run)
        self.assertIn("scripts/ci/qualify_sfh_build.py", run)
        self.assertIn("make prepare-ci-source-refs WRITE=1", run)
        self.assertIn("bash scripts/ci/check_qualification_harness.sh", run)
        self.assertIn('selection: [vendor, source]', run)
        self.assertIn("path: ${{ runner.temp }}/sfh-evidence/qualification.json", upload)
        self.assertIn("if-no-files-found: error", upload)
        self.assertNotIn("dist/", upload)

    def test_hybrid_selector_is_scoped_to_the_signed_build_step(self) -> None:
        workflow = (REPO_ROOT / ".github/workflows/supported-firmware.yaml").read_text()
        signed = workflow.split("\n  source-built-stmm:\n", 1)[1].split("\n  firmware:\n", 1)[0]
        setup, build = signed.split("      - name: Build and verify the bound signed image\n", 1)
        self.assertNotIn("STMM: ", setup)
        self.assertIn("          STMM: ${{ matrix.stmm }}", build.split("      - name: ", 1)[0])
        self.assertIn('CIX_RELEASE=unofficial STMM="${STMM}"', build)

    def test_build_ci_fetches_complete_history_for_minimised_export(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "build-branch-ci.yaml").read_text(
            encoding="utf-8"
        )

        self.assertIn("bash scripts/ci/fetch_sources.sh full", text.split("  source-model:", 1)[1])
        quality = (REPO_ROOT / ".github/workflows/source-quality.yaml").read_text()
        self.assertIn("checkout: [full, minimised]", quality)
        self.assertLess(quality.index("bash scripts/ci/fetch_sources.sh full"),
                        quality.index("scripts/ci/run_quality_container.sh"))

    def test_build_ci_checks_remote_source_coherence_before_expensive_jobs(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "build-branch-ci.yaml").read_text(
            encoding="utf-8"
        )

        self.assertIn("source-coherence:", text)
        self.assertIn("make check-remote-source-coherence REMOTE=origin", text)
        self.assertEqual(text.count("      - source-coherence"), 7)
        self.assertEqual(
            text.count("needs:\n      - classify\n      - source-coherence"),
            7,
        )
        source_model = text[
            text.index("  source-model:") : text.index("\n  current-source:")
        ]
        self.assertIn(
            "if: ${{ always() && contains(fromJSON('[\"full\", \"source\"]'), needs.classify.outputs.scope) }}",
            source_model,
        )
        self.assertIn("make prepare-ci-source-refs WRITE=1", source_model)
        self.assertIn("continue-on-error: true", source_model)
        self.assertEqual(source_model.count("if: ${{ always() }}"), 6)
        self.assertIn("make test-firmware-emulator", source_model)
        self.assertIn('[[ "${EMULATOR_OUTCOME}" == success ]]', source_model)
        self.assertIn('[[ "${PREPARE_OUTCOME}" == success ]]', source_model)
        self.assertIn("qualify_bootloader1_signatures.py --download", source_model)
        self.assertNotIn("--allow-unavailable", source_model)
        self.assertIn("needs.source-tests.result", source_model)
        self.assertIn('[[ "${BL1_OUTCOME}" == success ]]', source_model)
        self.assertIn("timeout-minutes: 90", source_model)
        self.assertIn("make check-remote-source-coherence REMOTE=origin", source_model)

    def test_source_only_scope_preserves_firmware_configuration(self) -> None:
        controller = (REPO_ROOT / CONTROLLER).read_bytes()
        self.assertNotEqual(firmware_workflow(controller), (controller,))
        timeout = controller.replace(b"timeout-minutes: 90", b"timeout-minutes: 60")
        changed_build = controller.replace(b"firmware_distro: trixie", b"firmware_distro: bookworm")
        for paths, previous, event, expected in (
            ([b"docs/src/install.md"], controller, "push", "docs"),
            ([b"FEATURES.md", b"docs/src/standalone-mm.md"], controller, "push", "docs"),
            ([b"FEATURES.md", b"scripts/ci/classify_firmware_ci.py"], controller, "push", "source"),
            ([b"scripts/ci/check_upstream_versions.py", CONTROLLER.encode()], timeout, "push", "source"),
            ([b"scripts/diagnostics/diagnose_pcie_smmu.py", b"scripts/diagnostics/orion_efi_wol.py",
              b"scripts/tests/test_diagnose_pcie_smmu.py", b"scripts/tests/test_firmware_update_safety.py",
              b"scripts/tests/test_orion_efi_wol.py", b"scripts/tests/test_orion_pptt.py"], controller, "push", "source"),
            ([b"scripts/tests/test_orion_pptt.py", b"config/refs-unofficial.json"], controller, "push", "full"),
            ([b"scripts/diagnostics/orion_efi_wol.py", b"Makefile"], controller, "push", "full"),
            ([b"scripts/diagnostics/inspect_ddr_config.py"], controller, "push", "full"),
            ([b"scripts/tests/test_optee_component.py"], controller, "push", "full"),
            ([CONTROLLER.encode()], changed_build, "push", "full"),
            ([b"config/refs-edk2.json"], controller, "push", "full"),
            ([b".github/workflows/supported-firmware.yaml"], controller, "push", "full"),
            ([b"docs/src/install.md"], controller, "workflow_dispatch", "full"),
            ([b"docs/src/install.md"], controller, "merge_group", "full"),
        ):
            with self.subTest(paths=paths, event=event), patch(
                "ci.classify_firmware_ci.git", side_effect=[b"\0".join(paths) + b"\0", previous, controller]
            ):
                self.assertEqual(classify("1" * 40, "2" * 40, event)[0], expected)

    def test_reusable_firmware_workflows_do_not_reuse_caller_concurrency(self) -> None:
        for name in ("deterministic-replay.yaml", "secure-boot-audit.yaml"):
            with self.subTest(workflow=name):
                text = (REPO_ROOT / ".github" / "workflows" / name).read_text(
                    encoding="utf-8"
                )
                self.assertIn("workflow_call:", text)
                self.assertNotIn(
                    "group: ${{ github.workflow }}-${{ github.run_id }}",
                    text,
                )

    def test_source_workflows_fetch_canonical_local_refs(self) -> None:
        for name in (*SOURCE_WORKFLOWS, "stmm-release-matched.yaml", "source-quality.yaml"):
            with self.subTest(workflow=name):
                text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
                self.assertIn("bash scripts/ci/fetch_sources.sh ", text)
                self.assertNotIn("git fetch --force", text)
                for job in re.split(r"(?m)^  [a-z0-9-]+:$", text):
                    if "fetch-depth: 0" in job:
                        self.assertIn("bash scripts/ci/fetch_sources.sh full", job)
                    if "bash scripts/ci/fetch_sources.sh full" in job:
                        self.assertIn("fetch-depth: 0", job)
                self.assertEqual(text.count("uses: actions/checkout@v7"), text.count("GIT_HTTP_LOW_SPEED_TIME:"))

    def test_local_runs_skip_github_only_qemu_and_upload_actions(self) -> None:
        for name in ("deterministic-replay.yaml", "manual-firmware-build.yaml", "secure-boot-audit.yaml"):
            with self.subTest(workflow=name):
                text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
                self.assertIn("if: ${{ env.ACT != 'true' }}\n        uses: docker/setup-qemu-action@v4", text)
                self.assertIn("env.ACT != 'true'", text[text.index("uses: actions/upload-artifact@v7") - 120 :])

    def test_parallel_firmware_jobs_isolate_worktrees_and_report_paths(self) -> None:
        replay = (REPO_ROOT / ".github" / "workflows" / "deterministic-replay.yaml").read_text(
            encoding="utf-8"
        )
        secure_boot = (REPO_ROOT / ".github" / "workflows" / "secure-boot-audit.yaml").read_text(
            encoding="utf-8"
        )

        self.assertIn("EDK2_CIX_WORKTREE_NAMESPACE: replay-${{ matrix.board }}", replay)
        self.assertIn(
            'artifact_root="${RUNNER_TEMP}/ci-artifacts/${FIRMWARE_BOARD}"',
            replay,
        )
        self.assertIn('path: ${{ runner.temp }}/ci-artifacts/**', replay)
        self.assertIn('[[ ! -s "${RUNNER_TEMP}/replay-worktree" ]]', replay)
        self.assertIn("EDK2_CIX_WORKTREE_NAMESPACE: metadata", secure_boot)
        self.assertIn(
            "EDK2_CIX_WORKTREE_NAMESPACE: >-\n"
            "            secure-boot-${{ matrix.board }}-fixes-${{ matrix.firmware_fixes }}"
            "-experimental-${{ matrix.experimental }}",
            secure_boot,
        )
        self.assertIn(
            'artifact_root="${RUNNER_TEMP}/ci-artifacts/${{ matrix.board }}-fixes-${{ matrix.firmware_fixes }}"',
            secure_boot,
        )
        self.assertIn('artifact_root+="-experimental-${{ matrix.experimental }}"', secure_boot)
        self.assertIn('path: ${{ runner.temp }}/ci-artifacts/**', secure_boot)
        self.assertIn('[[ -z "${FIRMWARE_CACHE:-}" || -z "${FIRMWARE_WORKTREE:-}" ]]', secure_boot)
        self.assertIn("strategy:\n      fail-fast: false\n      matrix:", secure_boot)

    def test_bl1_reports_use_host_storage_and_native_permission_coverage(self) -> None:
        secure_boot = (REPO_ROOT / ".github/workflows/secure-boot-audit.yaml").read_text()
        self.assertEqual(secure_boot.count("--report .cache/edk2-cix/qualification/bootloader1-validation.json"), 2)
        self.assertIn('cp .cache/edk2-cix/qualification/bootloader1-validation.json "${artifact_root}/"', secure_boot)
        replay = (REPO_ROOT / ".github/workflows/deterministic-replay.yaml").read_text()
        self.assertIn('REPLAY_BL1_REPORT="${RUNNER_TEMP}/bootloader1-validation.json"', replay)
        self.assertIn('test -s "${bl1_report}"', replay)
        self.assertIn('cp "${bl1_report}" "${artifact_root}/"', replay)
        source_model = (REPO_ROOT / ".github/workflows/build-branch-ci.yaml").read_text()
        self.assertIn("assert os.geteuid() != 0", source_model)
        self.assertIn("python3 -m unittest discover -s scripts -p test_bl1_report_permissions.py", source_model)
        self.assertIn("setpriv --reuid=65534 --regid=65534 --clear-groups", source_model)
        self.assertIn('[[ "${BL1_PERMISSIONS_OUTCOME}" == success ]]', source_model)

    def test_firmware_workflows_select_latest_source_explicitly(self) -> None:
        firmware = (REPO_ROOT / ".github" / "workflows" / "manual-firmware-build.yaml").read_text(
            encoding="utf-8"
        )
        secure_boot = (REPO_ROOT / ".github" / "workflows" / "secure-boot-audit.yaml").read_text(
            encoding="utf-8"
        )

        self.assertIn("scripts/build_profiles.py --profile latest --field release", firmware)
        self.assertNotIn("artefact_mode:", firmware)
        self.assertIn('"ARTEFACT_MODE=custom"', firmware)
        self.assertNotIn('"CIX_RELEASE=v1.2"', firmware)
        self.assertIn('"ENABLE_FIRMWARE_FIXES=${ENABLE_FIRMWARE_FIXES_INPUT}"', firmware)
        self.assertIn("default: false\n        description: Enable the project's opinionated firmware fixes", firmware)
        self.assertEqual(
            secure_boot.count("scripts/build_profiles.py --profile latest --field release"),
            2,
        )
        self.assertEqual(secure_boot.count("ARTEFACT_MODE=custom"), 3)
        self.assertIn("CIX_RELEASE=1.2 ENABLE_TF_A_FIXES=false", secure_boot)
        self.assertIn("trusted-source-chain.json", secure_boot)

    def test_no_firmware_workflow_depends_on_targetless_make(self) -> None:
        for name in ("deterministic-replay.yaml", "manual-firmware-build.yaml", "secure-boot-audit.yaml"):
            with self.subTest(workflow=name):
                lines = (REPO_ROOT / ".github" / "workflows" / name).read_text(
                    encoding="utf-8"
                ).splitlines()
                self.assertFalse(any(line.strip() == "make" for line in lines))

    def test_deterministic_replay_defaults_to_exact_current_upstream_release(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "deterministic-replay.yaml").read_text(
            encoding="utf-8"
        )

        self.assertIn("scripts/build_profiles.py --profile upstream --field replay_version", text)
        self.assertIn('source_target="${REPLAY_SOURCE_TARGET:-edk2-202208/radxa-$replay_version}"', text)
        self.assertIn('SOURCE_TARGET: ${{ matrix.release.source_target }}', text)
        self.assertIn('REPLAY_SOURCE_TARGET="${SOURCE_TARGET}"', text)
        self.assertNotIn("1.3.2", text)
        self.assertNotIn("unofficial-1.2.1", text)

    def test_deterministic_replay_validates_once_and_collects_its_reports(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "deterministic-replay.yaml").read_text(
            encoding="utf-8"
        )

        self.assertEqual(text.count('make deterministic-replay V=1'), 1)
        self.assertIn('REPLAY_CHECK_BASELINES=1', text)
        self.assertIn('if-no-files-found: error', text)
        self.assertNotIn("buildbox-audit-final-image-manifest", text)
        self.assertNotIn("buildbox-audit-acpi-regression", text)
        self.assertNotIn("scripts/audit_final_image_manifest.py", text)
        self.assertIn('report_root="${FIRMWARE_WORKTREE}/build-validation"', text)
        self.assertIn('--report-root "${artifact_root}/build-validation"', text)

    def test_local_docs_use_the_reproducible_container_path(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "build-docs.yaml").read_text(encoding="utf-8")
        self.assertEqual(text.count("if: ${{ env.ACT != 'true' }}"), 5)
        self.assertIn("./docs/scripts/run_docs_workflow_local.sh", text)
        self.assertIn('${GITHUB_WORKSPACE}/.cache/edk2-cix/docs', text)
        for assignment in (
            'docs_repository_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}"',
            'export MDBOOK_OUTPUT__HTML__EDIT_URL_TEMPLATE="${docs_repository_url}/edit/${docs_ref_name}/docs/{path}"',
            'export MDBOOK_OUTPUT__HTML__GIT_REPOSITORY_URL="${docs_repository_url}/tree/${docs_ref_name}"',
        ):
            self.assertIn(assignment, text)

        dockerfile = (REPO_ROOT / "docs" / "scripts" / "docs-workflow.Dockerfile").read_text(
            encoding="utf-8"
        )
        self.assertRegex(dockerfile, r"github:NixOS/nixpkgs/[0-9a-f]{40}")
        self.assertNotIn("channels.nixos.org", dockerfile)
        self.assertNotIn("profile install", dockerfile)
        self.assertIn('ENV NIX_CONFIG="connect-timeout = 5"', dockerfile)
        self.assertIn('RES_OPTIONS="no-aaaa"', dockerfile)
        self.assertIn("nix --connect-timeout 60", dockerfile)

        runner = (REPO_ROOT / "docs" / "scripts" / "run_docs_workflow_local.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn('docker build --progress plain "${build_args[@]}"', runner)
        self.assertIn('$(cksum "$dockerfile"', runner)
        self.assertNotIn('printf \'%s\' "$repo_root" | cksum', runner)

        build_runner = (REPO_ROOT / "docs" / "scripts" / "run_docs_build.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn('if [[ "$in_container" == 1 ]]', build_runner)
        self.assertIn("--option cachix.enable:bool false", build_runner)
        self.assertIn('export DOCS_CACHE_ROOT="$docs_cache_root"', build_runner)
        self.assertIn('! "$binary" --version', build_runner)

        installer = (REPO_ROOT / "docs" / "scripts" / "install_mdbook_toc.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn('&& "$binary" --version', installer)

    def test_local_act_removes_job_containers_and_container_owned_snapshots(self) -> None:
        runner = (REPO_ROOT / "scripts" / "ci/run_github_actions_with_act.sh").read_text(
            encoding="utf-8"
        )

        self.assertIn("cleanup_act_workspace()", runner)
        self.assertIn('repository_root="$(dirname -- "$git_common_dir")"', runner)
        self.assertIn('${repository_root}/.cache/edk2-cix/act-cache', runner)
        self.assertIn('${repository_root}/.cache/edk2-cix}', runner)
        self.assertIn("prepare_action_cache()", runner)
        self.assertIn('python3 "$script_dir/check_remote_source_coherence.py" --remote origin', runner)
        self.assertIn("ACT_ALLOW_REMOTE_REF_DRIFT", runner)
        self.assertIn("this run is not proof of GitHub equivalence", runner)
        self.assertIn('git -C "$cache_dir" update-ref -d refs/heads/HEAD', runner)
        self.assertIn('git -C "$cache_dir" fetch --quiet --depth 1 origin "$action_ref"', runner)
        self.assertIn('git -c advice.detachedHead=false clone --quiet', runner)
        self.assertIn("args+=(--action-offline-mode)", runner)
        self.assertIn('"${repo_root}/.cache/edk2-cix/act-workspaces/run."*', runner)
        self.assertIn(
            'if [[ "${1:-list}" == run || "$git_common_dir" != "$repo_root"/* ]]; then',
            runner,
        )
        self.assertIn('if [[ -n "$act_workspace" ]]; then', runner)
        self.assertIn('--env "EDK2_CIX_ACT_HOST_CACHE_ROOT=${act_host_cache_root}"', runner)
        self.assertIn('container_options="--volume=${git_common_dir}:${git_common_dir}:ro"', runner)
        self.assertIn("--entrypoint find", runner)
        self.assertIn("-mindepth 1 -depth -delete", runner)
        self.assertIn("args=(\n    --rm", runner)
        self.assertIn('--concurrent-jobs "$concurrent_jobs"', runner)
        self.assertIn('concurrent_jobs="${ACT_CONCURRENT_JOBS:-${EDK2_CIX_ACT_CONCURRENT_JOBS:-1}}"', runner)
        self.assertIn("done < <(docker ps -aq 2>/dev/null || true)", runner)
        self.assertNotIn("--filter label=edk2-cix.buildbox.image", runner)
        self.assertIn('"${act_workspace}/"*', runner)
        self.assertIn('docker rm -f "$container_id"', runner)
        self.assertIn('status "Isolated CI snapshot: ${act_workspace}"', runner)
        self.assertIn('status "Persistent local cache: ${act_host_cache_root}"', runner)
        self.assertIn('status "Concurrent jobs: ${concurrent_jobs}"', runner)
        self.assertNotIn("Isolated linked-worktree snapshot", runner)
        self.assertNotIn("--volume=${repo_root}/.worktrees", runner)

        docs_runner = (REPO_ROOT / "docs" / "scripts" / "run_docs_workflow_local.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn('host_cache_root="${EDK2_CIX_ACT_HOST_CACHE_ROOT:-}"', docs_runner)
        self.assertIn('-e EDK2_CIX_DOCS_CACHE_ROOT=/docs-cache', docs_runner)
        self.assertIn('-v "${host_cache_root}/docs:/docs-cache"', docs_runner)
        self.assertIn("cp -a /docs-cache/book/html", docs_runner)

        makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("ACT_CONCURRENT_JOBS ?= 1", makefile)
        self.assertEqual(
            makefile.count('ACT_CONCURRENT_JOBS="$(ACT_CONCURRENT_JOBS)"'),
            3,
        )
        self.assertNotIn('docs/src/build.md, "Test GitHub Actions Locally"', makefile)


if __name__ == "__main__":
    unittest.main()
