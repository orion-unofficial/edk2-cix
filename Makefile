include scripts/orion-options.mk

SFH ?= vendor
ifneq ($(words $(strip $(SFH))),1)
$(error SFH supports vendor or source)
endif
ifeq ($(filter vendor source,$(strip $(SFH))),)
$(error SFH supports vendor or source)
endif

STMM ?= vendor
ifeq ($(filter $(strip $(STMM)),vendor unofficial),)
$(error STMM supports vendor or unofficial)
endif
ifeq ($(strip $(STMM)),unofficial)
ifneq ($(strip $(CIX_RELEASE)),unofficial)
$(error STMM=unofficial requires CIX_RELEASE=unofficial)
endif
endif

STMM_SERVICES ?= vendor
ifneq ($(words $(strip $(STMM_SERVICES))),1)
$(error STMM_SERVICES supports vendor or source)
endif
ifeq ($(filter vendor source,$(strip $(STMM_SERVICES))),)
$(error STMM_SERVICES supports vendor or source)
endif
ifeq ($(strip $(STMM_SERVICES)),source)
ifneq ($(strip $(STMM)),unofficial)
$(error STMM_SERVICES=source requires STMM=unofficial)
endif
endif

ifneq ($(strip $(CIX_RELEASE)),)
ifeq ($(filter 1.2 v1.2 V1.2 unofficial,$(strip $(CIX_RELEASE))),)
$(error CIX_RELEASE supports only 1.2 (or v1.2) or unofficial)
endif
ifneq ($(strip $(ARTEFACT_MODE)),)
ifneq ($(ARTEFACT_MODE),custom)
$(error CIX_RELEASE requires ARTEFACT_MODE=custom)
endif
endif
endif

SHELL := /bin/sh
.DEFAULT_GOAL := firmware

PYTHON ?= python3
PYTHONPYCACHEPREFIX ?= $(CURDIR)/.cache/edk2-cix/pycache
export PYTHONPYCACHEPREFIX
V ?= 0
DEBUG ?= 0
PROFILE ?=
RELEASE ?=
PERSIST ?= 0
WORKTREE ?=
TARGET_REF ?=
SOURCE_REFS ?=
REMOTE ?= origin
SOURCE_UNOFFICIAL_REF ?=
BASE_REF ?=
COMMIT_MESSAGE ?=
COMMIT_MESSAGE_FILE ?=
SIGNOFF ?= 0
SOURCE_LIFECYCLE_NORMALISE ?= exact
INSTALL_ROOT ?= /boot/efi
INSTALL_SOURCE ?=
FORCE ?= 0
WRITE ?= 0
CHECK ?= 0
VERIFY ?= 1
RENDER_GENERATED ?= 0
UPDATE_RELEASE_TAGS ?= 0
DELETE ?= 0
REPACK ?= 1
KEEP ?= 0
ARTEFACT_MODE ?= custom
FIRMWARE_BOARD ?= O6
# Product paths follow the board. Accept matching old invocations, but never
# permit an O6 image to be staged under the O6N product name (or vice versa).
FIRMWARE_PRODUCT_EXPECTED := $(if $(filter O6N,$(FIRMWARE_BOARD)),orion-o6n,orion-o6)
ifneq ($(strip $(FIRMWARE_PRODUCT)),)
ifneq ($(FIRMWARE_PRODUCT),$(FIRMWARE_PRODUCT_EXPECTED))
$(error FIRMWARE_PRODUCT is derived from FIRMWARE_BOARD=$(FIRMWARE_BOARD); expected $(FIRMWARE_PRODUCT_EXPECTED). Select only FIRMWARE_BOARD)
endif
endif
override FIRMWARE_PRODUCT := $(FIRMWARE_PRODUCT_EXPECTED)
FIRMWARE_TARGET ?= RELEASE
FIRMWARE_DISTRO ?=
FIRMWARE_VALIDATE_ON_BUILD ?= 0
BUILDBOX_PLATFORM ?=
ENABLE_FIRMWARE_FIXES ?=
ENABLE_CORE_ORDER ?=
ENABLE_EXPERIMENTAL_UEFI_SETTINGS ?=
DEBUG_ON_UART3 ?=
UART3_ENABLE ?=
DEBUG_VERBOSE ?=
DEBUG_PRINT_ERROR_LEVEL ?=
DEBUG_ALLOW_LARGE_IMAGE ?= 0
CIX_RELEASE ?=
ENABLE_TF_A_FIXES ?=
QUALITY_IMAGE ?= edk2-cix-build-quality:latest
UPSTREAM_VERSION_MODE ?= policy
UPSTREAM_VERSION_ONLY ?=
UPSTREAM_VERSION_FORMAT ?= text
UPSTREAM_VERSION_SNAPSHOT ?=
ACT_WORKFLOW ?=
ACT_EVENT ?= workflow_dispatch
ACT_JOB ?=
ACT_MATRIX ?=
ACT_SECRET_FILE ?=
ACT_EXTRA_ARGS ?=
ACT_CONCURRENT_JOBS ?= 1
ACT_CONTAINER_ARCH ?= auto
ACT_RUNNER_IMAGE ?=
ACT_ALLOW_REMOTE_REF_DRIFT ?= 0
REPLAY_SOURCE_TARGET ?= edk2-202208/radxa-$(REPLAY_VERSION)
REPLAY_UPSTREAM_REPOSITORY ?= radxa-pkg/edk2-cix
REPLAY_DOWNLOAD ?= 1
REPLAY_INPUT ?=
REPLAY_BUILD_OPTIONS ?=
REPLAY_BUILD_DATE ?=
REPLAY_WORKTREE_FILE ?=
REPLAY_BL1_REPORT ?=
REPLAY_CHECK_BASELINES ?= 0
# Load these small policy fields once, only when a consuming target needs them.
POLICY_RELEASE_DEFAULTS = $(eval POLICY_RELEASE_DEFAULTS := $(shell $(PYTHON) scripts/build_profiles.py --print-policy-defaults))$(POLICY_RELEASE_DEFAULTS)
REPLAY_VERSION ?= $(word 1,$(POLICY_RELEASE_DEFAULTS))
DOCS_BUILD_MODE ?= auto
CONFLICT_PATHS ?=
CONFLICT_EDITOR ?=
PRESERVE_SYMLINKS ?= 1
ALLOW_CONFLICT_MARKERS ?= 0
FIRST_OUTPUT_PROBE ?= 0
BUILD_DIST_ROOT ?= $(CURDIR)/dist
FIRMWARE_CACHE_ROOT ?= $(CURDIR)/.cache/edk2-cix/firmware

define PROGRESS_PROBE
	@printf '%s\n' '$(1)' >&2; if [ "$(FIRST_OUTPUT_PROBE)" = "1" ]; then exit 0; fi
endef

define PRINT_HELP_SHELL_PROLOGUE
	set -eu; \
		help_pad=31; \
		nested_help_pad=29; \
		help_gap=2; \
		help_width=80; \
		desc_width=$$((help_width - 2 - help_pad - help_gap)); \
		desc_indent=$$(printf '%*s' "$$((2 + help_pad + help_gap))" ''); \
		nested_desc_indent=$$(printf '%*s' "$$((4 + nested_help_pad + help_gap))" ''); \
		print_help_line() { \
			label="$$1"; \
			desc="$$2"; \
		if [ "$${#label}" -le "$$help_pad" ]; then \
			first_indent=$$(printf '  %-*s%*s' "$$help_pad" "$$label" "$$help_gap" ''); \
			printf '%b\n' "$$desc" | fold -s -w "$$desc_width" | \
				awk -v first="$$first_indent" -v cont="$$desc_indent" \
					'{ sub(/ +$$/, "", $$0) } NR == 1 { print first $$0; next } { sub(/^ +/, "", $$0); print cont $$0 }'; \
		else \
			printf '  %s\n' "$$label"; \
				printf '%b\n' "$$desc" | fold -s -w "$$desc_width" | \
					awk -v cont="$$desc_indent" \
						'{ sub(/^ +/, "", $$0); sub(/ +$$/, "", $$0); print cont $$0 }'; \
			fi; \
		}; \
		print_help_variable() { \
			label="$$1"; \
			desc="$$2"; \
			if [ "$${#label}" -le "$$nested_help_pad" ]; then \
				first_indent=$$(printf '    %-*s%*s' "$$nested_help_pad" "$$label" "$$help_gap" ''); \
				printf '%b\n' "$$desc" | fold -s -w "$$desc_width" | \
					awk -v first="$$first_indent" -v cont="$$nested_desc_indent" \
						'{ sub(/ +$$/, "", $$0) } NR == 1 { print first $$0; next } { sub(/^ +/, "", $$0); print cont $$0 }'; \
			else \
				printf '    %s\n' "$$label"; \
				printf '%b\n' "$$desc" | fold -s -w "$$desc_width" | \
					awk -v cont="$$nested_desc_indent" \
						'{ sub(/^ +/, "", $$0); sub(/ +$$/, "", $$0); print cont $$0 }'; \
			fi; \
		}; \
		print_help_note() { \
			printf '%b\n' "$$1" | fold -s -w "$$desc_width" | \
				awk -v cont="$$desc_indent" \
					'{ sub(/^ +/, "", $$0); sub(/ +$$/, "", $$0); print cont $$0 }'; \
		}; \
		print_subtitle() { \
			printf '\n  %s\n\n' "$$1"; \
		}; \
		print_section() { \
			printf '\n%s\n\n' "$$1"; \
		}
endef

.PHONY: firmware help help-vars help-dev help-dev-source help-dev-verify help-dev-maintenance help-source-targets build build-all deterministic-replay rolling-bookworm-replay install zip targz clean realclean prune buildbox-firmware-build buildbox-firmware-stage docs-build docs-workflow-local \
	test test-local lint test-firmware-emulator qualify-firmware-emulator build-stmm-component \
	extract-vendor-delta render-release-branch uplift-edk2-release uplift-radxa-release select-unofficial-line integrate-source-release import-changes import-unofficial-commits inspect-import-conflicts resolve-conflicts \
	propagate-release-branches promote-unofficial-compatibility promote-unofficial-release update-release-tags \
	verify-release-branch verify-build-matrix verify-manifest-integrity check-ref-integrity verify-minimised-clone check-identity-integrity verify-identity-integrity check-vendor-workflow-drift refresh-vendor-workflow-baseline check-upstream-versions check-source-metadata check-remote-source-coherence prepare-ci-source-refs check-help-cache check-first-output-latency refresh-source-metadata refresh-help-cache ref-report cleanup-report create-minimised-clone publish-source-update \
	gha-act-list gha-act-dry-run gha-act-run \
	extract-vendor-delta-help render-release-branch-help uplift-edk2-release-help uplift-radxa-release-help select-unofficial-line-help integrate-source-release-help \
	import-changes-help import-unofficial-commits-help inspect-import-conflicts-help resolve-conflicts-help promote-unofficial-compatibility-help promote-unofficial-release-help update-release-tags-help \
	verify-release-branch-help verify-build-matrix-help verify-source-policy-help verify-source-lifecycle-help \
	check-ref-integrity-help check-identity-integrity-help verify-identity-integrity-help check-vendor-workflow-drift-help check-upstream-versions-help check-source-metadata-help check-remote-source-coherence-help refresh-source-metadata-help publish-source-update-help \
	create-minimised-clone-help verify-minimised-clone-help prune-help refresh-help-cache-help check-help-cache-help check-first-output-latency-help ref-report-help cleanup-report-help

help:
	@$(PRINT_HELP_SHELL_PROLOGUE); \
	printf '%s\n' 'edk2-cix firmware build targets'; \
	print_section 'Build Targets'; \
	print_help_line 'make' 'Rebuild and byte-compare the latest published Radxa firmware. Policy default: Radxa $(word 1,$(POLICY_RELEASE_DEFAULTS)) for O6.'; \
	print_help_line 'make PROFILE=latest' 'Build from the maintained EDK2 $(word 2,$(POLICY_RELEASE_DEFAULTS))/Radxa $(word 3,$(POLICY_RELEASE_DEFAULTS)) source stack. Opinionated fixes remain disabled unless ENABLE_FIRMWARE_FIXES=true is also set.'; \
	print_help_line 'make build' 'Build one firmware image in buildbox for the selected board and source target.'; \
	print_help_line 'make deterministic-replay' 'Render the replay-capable vendor source target and run byte-identical replay for the selected board.'; \
	print_help_line 'make install' 'Build one firmware payload in buildbox, safety-check it on the local host, then install it for the selected board and source target.'; \
	print_help_line 'make build-all' 'Build a distributable archive in buildbox containing all supported firmware build variants for the selected board and source target.'; \
	print_help_note 'See make help-source-targets for the available and default source targets.'; \
	print_help_line 'make zip' 'Create a firmware .zip via the buildbox.'; \
	print_help_line 'make targz' 'Create a firmware .tar.gz via the buildbox.'; \
	printf '\n'; \
	print_help_line 'make clean' 'Remove stale filesystem cache entries.'; \
	print_help_line 'make realclean' 'Remove all filesystem cache entries.'; \
	print_section 'Buildbox Targets'; \
	print_help_line 'make buildbox-firmware-build' 'Delegate firmware build through the rendered firmware tree buildbox wrapper.'; \
	print_help_line 'make buildbox-firmware-stage' 'Build and verify one payload under BUILD_DIST_ROOT/staged, or inert enlarged evidence under BUILD_DIST_ROOT/offline. Print its path and payload-manifest.json.'; \
	print_section 'Help Targets'; \
	print_help_line 'make help' 'Show this help.'; \
	print_help_line 'make help-vars' 'Show common build variables.'; \
	print_help_line 'make help-source-targets' 'List configured firmware source targets.'; \
	print_help_line 'make help-dev' 'Show the developer tooling help index.'; \
	print_help_line 'make help-dev-source' 'Show source integration and import workflow targets.'; \
	print_help_line 'make help-dev-verify' 'Show source rendering, verification, and integrity-check targets.'; \
	print_help_line 'make help-dev-maintenance' 'Show minimised-repo, cache, CI, docs, and quality targets.'

help-vars:
	@$(PRINT_HELP_SHELL_PROLOGUE); \
	print_section 'Common Build Variables'; \
	print_help_line 'PROFILE=upstream|latest' 'Select the high-level behavior of a targetless make invocation. upstream replays Radxa $(word 1,$(POLICY_RELEASE_DEFAULTS)); latest builds maintained EDK2 $(word 2,$(POLICY_RELEASE_DEFAULTS))/Radxa $(word 3,$(POLICY_RELEASE_DEFAULTS)) with firmware fixes disabled by default.\nDefault: upstream.'; \
	print_help_line 'RELEASE=<source-target>' "Select a configured firmware source target.\nUse names from 'make help-source-targets' or a full source/cache/release/... branch name.\nSource: selected EDK2 and Radxa release, plus custom changes. Matching vendor-signed early-boot payloads are retained."; \
	print_help_note 'See make help-source-targets for the available and default source targets.'; \
	print_help_line 'FIRMWARE_BOARD=O6|O6N' 'Select the firmware board.\nDefault: O6.'; \
	print_help_line 'FIRMWARE_TARGET=RELEASE|DEBUG' 'Select the firmware build target.\nDefault: RELEASE.'; \
	print_help_line 'ACPICA_VERSION=YYYYMMDD' 'Select a stable release instead of latest. Use ACPICA_IDENTITY=version:commit:sha256 with ACPICA_ARCHIVE=/path/to/archive for offline builds.'; \
	print_help_line 'FIRMWARE_DISTRO=trixie|bookworm' 'Select the buildbox distro when the rendered firmware branch supports an override. Leave unset for the selected source-target policy default.'; \
	print_help_line 'ARTEFACT_MODE=custom|upstream' 'Select the firmware artefact mode passed to rendered firmware builds. See README.md, "What does a bare make build?", for the difference.\nDefault for explicit source-build targets: custom.'; \
	print_section 'Custom Build Gates'; \
	print_help_line 'ENABLE_FIRMWARE_FIXES=true|false' 'Enable opt-in custom firmware fixes for O6/O6N. This changes firmware metadata and setup behavior; see FIXES.md in the rendered source target for details.\nDefault: false.'; \
	print_help_line 'TF_A=auto|vendor|unofficial' 'Custom builds. Auto preserves CIX_RELEASE or the ordinary vendor package. Unofficial replaces only TF-A in the original bundle and requires a full image.\nDefault: auto'; \
	print_help_line 'CIX_RELEASE=1.2|v1.2|unofficial' 'Custom builds only: compile BL31 and OP-TEE from curated CIX V1.2 sources (unofficial selects the maintained OP-TEE component) and sign their trusted FIP with the published CIX key chain. Uses the pinned CIX 2026Q1 BL1. Leave empty for stock vendor early boot. Offline chain checks do not prove hardware acceptance.\nDefault: empty.'; \
	print_help_line 'STMM=vendor|unofficial' 'StandaloneMM selection. Default: vendor. unofficial uses the shared EDK2 202611 component on admitted O6 RELEASE targets, independently of the normal-world base. Historical 202608 checkpoints retain their original component. See docs/src/standalone-mm.md for the selection matrix and validation scope.'; \
	print_help_line 'ENABLE_EXT4=true|false' 'Include the read-only ext4 driver in an individual custom build. Default false. Independent of ENABLE_FIRMWARE_FIXES.'; \
	print_help_line 'ENABLE_DEVICETREE=true|false' 'Keep dual-mode firmware by default. Use false for one custom ACPI-only build.'; \
	print_help_line 'FIRMWARE_NETWORK=auto|on|off|no-boot' 'Custom builds. Preserve the board default, include firmware networking, remove it, or keep it without built-in PXE and HTTP boot.'; \
	print_help_line 'ENABLE_INLINE_ECC=auto|false|true' 'Experimental vendor-SE DDR request. Explicit values require full SPI application and recovery.'; \
	print_help_line 'RTL8126_DRIVER=auto|undi|snp|off' 'Select vendor UNDI (default with networking), native RTL8126 SNP or neither.'; \
	print_help_line 'RTL8126_UNDI=auto|on|off' 'Select Realtek UNDI independently. Auto follows firmware networking. On requires networking.'; \
	print_help_line 'X86_OPROM_EMULATOR=auto|on|off' 'Select the x64 UEFI emulator independently. Auto includes it on O6 only. All three switches also accept true/false, yes/no and 1/0.'; \
	print_help_line 'SFH=vendor|source' 'Sensor fusion hub. Source requires an O6 RELEASE full-image build on maintained Radxa 1.2.4 or 1.3.3 with EDK2 202611 and vendor early boot. Default: vendor.'; \
	print_help_line 'STMM_SERVICES=vendor|source' 'Service implementation for STMM=unofficial. Default: vendor. The source option requires the maintained shared EDK2 202611 profile on O6 RELEASE.'; \
	print_help_line 'ENABLE_TF_A_FIXES=true|false' 'Suppress the fuse-query notice on supported source TF-A. Maintained correctness fixes are unconditional.\nDefault: false.'; \
	print_help_line 'ENABLE_CORE_ORDER=cix|performance' 'Choose how custom firmware numbers CPUs exposed to the OS. cix keeps vendor order; performance keeps the boot CPU first, then orders A720 pairs before A520 cores without changing ACPI UIDs.\nDefault: unset, which behaves like cix.\nRequires ENABLE_FIRMWARE_FIXES=true for performance.'; \
	print_help_line 'ENABLE_EXPERIMENTAL_UEFI_SETTINGS=true|false' 'Enable the experimental Radxa settings overlay for O6/O6N, including RTC wakeup and selected power controls, with SR-IOV remaining O6-only.\nDefault: false.'; \
	print_help_line 'UART3_ENABLE=true|false' 'Expose UART3 to ACPI and mux its header pins as UART instead of GPIO. This consumes header GPIO105/GPIO106 while enabled.\nDefault: false.'; \
	print_help_line 'DEBUG_ON_UART3=true|false' 'Route firmware DEBUG() output to UART3; implies UART3_ENABLE=true.\nDefault: unset; custom builds keep DEBUG() on UART2.'; \
	print_help_line 'DEBUG_VERBOSE=true|false' 'Re-enable RELEASE logging while retaining other RELEASE code gates. The signed FIP must fit its selected allocation; category masks are not size predictions.\nDefault: false; ordinary RELEASE logging gates remain in effect.'; \
	print_help_line 'DEBUG_PRINT_ERROR_LEVEL=<u32>' 'Select defined DEBUG_* category bits; undefined bits are rejected. make help-debug RELEASE=... lists the selected source categories.\nDefault with DEBUG_VERBOSE=false: 0x80000040; with true: all defined bits (0x83FB55FF on 202608).'; \
	print_help_line 'DEBUG_ALLOW_LARGE_IMAGE=0|1' 'Custom builds only: non-default DEBUG_PRINT_ERROR_LEVEL values can increase image size and fail the build without this opt-in. DEBUG_VERBOSE=true also selects all categories by default. Permit audited extra BL33 flash space when needed; small images retain their layout, enlarged images are full-only, for offline tests without an update kit. Do not flash.\nDefault: 0; physical size and signature checks always apply.'; \
	print_section 'Generic Build Controls'; \
	print_help_line 'V=0|1' 'Verbosity. V=0 is concise; V=1 shows script/build detail.\nDefault: 0.'; \
	print_help_line 'DEBUG=0|1' 'Show tooling tracebacks and unfiltered EDK2 diagnostics; does not enable firmware DEBUG logging.\nDefault: 0.'; \
	print_section 'Build Output Locations'; \
	print_help_line 'BUILD_DIST_ROOT=<path>' 'Directory where build-branch builds mirror rendered worktree archives, staged payloads, and key raw firmware images.\nDefault: ./dist.'; \
	print_help_line 'FIRMWARE_CACHE_ROOT=<path>' 'Persistent build-branch firmware cache root shared by rendered worktree builds, including ccache, buildbox temporary state, and CIX release caches.\nDefault: ./.cache/edk2-cix/firmware.'; \
	print_section 'Replay Variables'; \
	print_help_line 'REPLAY_INPUT=<path>' 'Published edk2-cix .deb, extracted release directory, or cix_flash_all.bin to replay. If unset, make deterministic-replay downloads REPLAY_VERSION from REPLAY_UPSTREAM_REPOSITORY unless REPLAY_DOWNLOAD=0.\nDefault: unset.'; \
	print_help_line 'REPLAY_SOURCE_TARGET=<target>' 'Exact upstream source target rendered before delegating to the firmware tree deterministic-replay target.\nDefault: edk2-202208/radxa-<REPLAY_VERSION>.'; \
	print_help_line 'REPLAY_UPSTREAM_REPOSITORY=<owner/name>' 'GitHub repository used to resolve and download the release package when REPLAY_INPUT is unset.\nDefault: radxa-pkg/edk2-cix.'; \
	print_help_line 'REPLAY_DOWNLOAD=0|1' 'When REPLAY_INPUT is unset, download the REPLAY_VERSION package before replay. Set to 0 to reuse an existing rendered replay cache instead.\nDefault: 1.'; \
	print_help_line 'REPLAY_BUILD_OPTIONS=<path>' 'BuildOptions file used when REPLAY_INPUT points directly at cix_flash_all.bin.\nDefault: unset.'; \
	print_help_line 'REPLAY_BUILD_DATE=<iso8601>' 'Fallback build timestamp when replay inputs do not include BuildOptions.\nDefault: unset.'; \
	print_help_line 'REPLAY_VERSION=<version>' 'Release tag, exact upstream Radxa source version, and replay validation profile passed to the rendered firmware tree.\nPolicy default: $(word 1,$(POLICY_RELEASE_DEFAULTS)).'; \
	print_section 'Install Variables'; \
	print_help_line 'INSTALL_ROOT=<path>' 'Firmware install root.\nDefault: /boot/efi.'; \
	print_help_line 'FORCE=0|1' 'Allow make install to replace existing firmware payload files beneath INSTALL_ROOT after the pre-install safety checks pass.\nDefault: 0.'; \
	print_section 'Source Target Selection'; \
	print_help_line 'make help-source-targets' 'List firmware source-target names generated from source refs.'; \
	printf '\n%s\n' 'For source-update and maintainer variables, run: make help-dev'

help-dev:
	@$(PRINT_HELP_SHELL_PROLOGUE); \
	print_section 'Developer Help'; \
	print_help_line 'make help-dev-source' 'Show source integration, import, conflict-resolution, and release-tag update targets.'; \
	print_help_line 'make help-dev-verify' 'Show rendering, source-model verification, metadata refresh, and integrity-check targets.'; \
	print_help_line 'make help-dev-maintenance' 'Show minimised-repository, cache/reporting, local CI, documentation, and quality targets.'; \
	print_section 'Common Variables'; \
	print_help_variable 'V=0|1' 'Verbosity. V=0 is concise; V=1 shows script/build detail.\nDefault: 0.'; \
	print_help_variable 'DEBUG_ALLOW_LARGE_IMAGE=0|1' 'Non-default DEBUG_PRINT_ERROR_LEVEL values or all-category DEBUG_VERBOSE logging can exceed the original BL33 slot and fail without this opt-in. Permit audited extra space for offline custom full images only (no update kit or OTA, do not flash); size and signature checks remain mandatory. Default: 0.'; \
	print_help_variable 'DEBUG=0|1' 'Show tooling tracebacks and unfiltered EDK2 diagnostics; does not enable firmware DEBUG logging.\nDefault: 0.'; \
	print_section 'Help Targets'; \
	print_help_line 'make help-source-targets' 'Show configured firmware source targets.'; \
	printf '\n'; \
	print_help_line 'make render-release-branch-help' 'Show render-release-branch arguments.'; \
	print_help_line 'make verify-release-branch-help' 'Show verify-release-branch arguments.'; \
	print_help_line 'make verify-build-matrix-help' 'Show verify-build-matrix arguments.'; \
	print_help_line 'make verify-source-policy-help' 'Show verify-source-policy arguments.'; \
	print_help_line 'make verify-source-lifecycle-help' 'Show verify-source-lifecycle arguments.'; \
	print_help_line 'make extract-vendor-delta-help' 'Show extract-vendor-delta arguments.'; \
	print_help_line 'make uplift-edk2-release-help' 'Show uplift-edk2-release arguments.'; \
	print_help_line 'make uplift-radxa-release-help' 'Show uplift-radxa-release arguments.'; \
	print_help_line 'make integrate-source-release-help' 'Show integrate-source-release arguments.'; \
	print_help_line 'make import-changes-help' 'Show import-changes arguments.'; \
	print_help_line 'make import-unofficial-commits-help' 'Show import-unofficial-commits arguments.'; \
	print_help_line 'make inspect-import-conflicts-help' 'Show inspect-import-conflicts arguments.'; \
	print_help_line 'make resolve-conflicts-help' 'Show resolve-conflicts arguments.'; \
	print_help_line 'make promote-unofficial-compatibility-help' 'Show retained EDK2 compatibility promotion arguments.'; \
	print_help_line 'make promote-unofficial-release-help' 'Show promote-unofficial-release arguments.'; \
	print_help_line 'make update-release-tags-help' 'Show update-release-tags arguments.'; \
	print_help_line 'make check-ref-integrity-help' 'Show check-ref-integrity arguments.'; \
	print_help_line 'make check-identity-integrity-help' 'Show check-identity-integrity arguments.'; \
	print_help_line 'make verify-identity-integrity-help' 'Show verify-identity-integrity arguments.'; \
	print_help_line 'make check-vendor-workflow-drift-help' 'Show check-vendor-workflow-drift arguments.'; \
	print_help_line 'make check-upstream-versions-help' 'Show check-upstream-versions arguments.'; \
	print_help_line 'make check-source-metadata-help' 'Show check-source-metadata arguments.'; \
	print_help_line 'make refresh-source-metadata-help' 'Show refresh-source-metadata arguments.'; \
	print_help_line 'make create-minimised-clone-help' 'Show create-minimised-clone arguments.'; \
	print_help_line 'make verify-minimised-clone-help' 'Show verify-minimised-clone arguments.'; \
	print_help_line 'make prune-help' 'Show prune arguments.'; \
	print_help_line 'make ref-report-help' 'Show ref-report arguments.'; \
	print_help_line 'make cleanup-report-help' 'Show cleanup-report arguments.'

help-dev-source:
	@$(PRINT_HELP_SHELL_PROLOGUE); \
	print_section 'Source Integration'; \
	print_help_line 'make extract-vendor-delta' 'Produce a read-only vendor/source comparison report or diff.'; \
	print_help_line 'make uplift-edk2-release' 'Run the mechanical stages for a new upstream EDK2 stable release.'; \
	print_help_line 'make uplift-radxa-release' 'Carry one unofficial firmware line onto the next Radxa release.'; \
	print_help_line 'make select-unofficial-line' 'Select a validated Unofficial line as the default source target.'; \
	print_help_line 'make integrate-source-release' 'Integrate new upstream/vendor source refs.'; \
	print_help_line 'make import-changes' 'Extract a patch from a materialised, legacy, or broader source tree into source/unofficial refs.'; \
	print_help_line 'make import-unofficial-commits' 'Update a source/unofficial source branch from an already unofficial-based topic branch.'; \
	print_help_line 'make inspect-import-conflicts' 'Inspect a paused import operation with symlink-aware conflict reporting.'; \
	print_help_line 'make resolve-conflicts' 'Batch-resolve paused import conflicts in scratch trees with symlink-aware vimdiff panes.'; \
	print_help_line 'make propagate-release-branches' 'Replay the policy-selected Unofficial line-tip changes onto retained legacy EDK2 branches.'; \
	print_help_line 'make promote-unofficial-compatibility' 'Port the retained Unofficial compatibility source onto a newer EDK2 base.'; \
	print_help_line 'make promote-unofficial-release' 'Port a policy-selected Unofficial line onto a newer EDK2 base and record an exact checkpoint.'; \
	print_help_line 'make update-release-tags' 'Move source/unofficial/edk2/stable-* tags to matching release-branch heads after validation.'; \
	print_subtitle 'Variables:'; \
	print_help_variable 'TYPE=upstream|vendor|unofficial' 'For integrate-source-release. upstream updates base component refs; vendor updates Radxa or CIX layers; unofficial records a reviewed descendant correction to an existing checkpoint.'; \
	print_help_variable 'COMPONENT=<name>' 'For TYPE=upstream: edk2, edk2-platforms, edk2-non-osi, tf-a, or op-tee.'; \
	print_help_variable 'VENDOR=radxa|cix' 'For TYPE=vendor. Radxa records vendor-published or ported EDK2 source trees; CIX updates the TF-A/OP-TEE release bundle.'; \
	print_help_variable 'RELEASE=<name>' 'For source integration: release, tag, or source version name.'; \
	print_help_variable 'REF=<ref>' 'Input ref/object for source integration, or source ref for verify-source-policy.'; \
	print_help_variable 'EDK2_REF=<ref>' 'For uplift-edk2-release. Explicit EDK2 upstream object to record instead of the matching release tag.'; \
	print_help_variable 'EDK2_PLATFORMS_REF=<ref>' 'For uplift-edk2-release. Explicit edk2-platforms companion object to record.'; \
	print_help_variable 'EDK2_NON_OSI_REF=<ref>' 'For uplift-edk2-release. Explicit edk2-non-osi companion object to record.'; \
	print_help_variable 'COMPATIBILITY_REF=<ref>' 'For uplift-edk2-release. Resolved retained EDK2 compatibility source-port commit from a conflict handoff.'; \
	print_help_variable 'EDK2_BASE=<release>' 'EDK2 base used when integrating Radxa vendor sources.'; \
	print_help_variable 'FROM_EDK2_BASE=<release>' 'Previous EDK2 base used when porting a Radxa or unofficial source tree to a newer EDK2 base.'; \
	print_help_variable 'ARM_BASE=<release>' 'Arm upstream base used when recording a CIX TF-A or OP-TEE component uplift.'; \
	print_help_variable 'RADXA_RELEASE=<release>|all' 'For uplift-edk2-release. Carry one release, all releases in LINE, or all lines.\nDefault: config/policies.json current_radxa_release.'; \
	print_help_variable 'FROM_RELEASE=<release>' 'For uplift-radxa-release. Previous Radxa release for the adjacent vendor delta.'; \
	print_help_variable 'TO_RELEASE=<release>' 'For uplift-radxa-release. New Radxa release to integrate.'; \
	print_help_variable 'LINE=<major.minor>' 'For EDK2 uplift, restrict selection to a Radxa line. RADXA_RELEASE=all without LINE selects all lines. For Radxa uplift or line selection, name the development line. Default for Radxa uplift: TO_RELEASE major.minor.'; \
	print_help_variable 'FROM_UNOFFICIAL_REF=<ref>' 'For uplift-radxa-release. Reviewed source that deliberately overrides the previous exact checkpoint, normally to initialise a new line.'; \
	print_help_variable 'PORT_REF=<ref>' 'For uplift-radxa-release. Resolved Radxa port commit from a conflict handoff.'; \
	print_help_variable 'UNOFFICIAL_REF_STAGE=auto|source|overlay|final' 'For uplift-radxa-release. Resume stage represented by UNOFFICIAL_REF; auto reads the conflict-stage trailer when available.\nDefault: auto.'; \
	print_help_variable 'RESOLVED_REF_STAGE=auto|source|overlay|final' 'For promote-unofficial-release. Resume stage represented by RESOLVED_REF; use final only for a reviewed complete tree.\nDefault: auto.'; \
	print_help_variable 'MAKE_DEFAULT=0|1' 'For uplift-radxa-release. Select the updated line as the default source target.'; \
	print_help_variable 'CHECKPOINT_ONLY=0|1' 'For uplift-radxa-release. Create an exact checkpoint without moving the active line.'; \
	print_help_note 'After validating an existing line, use make select-unofficial-line LINE=<major.minor> [WRITE=1] to promote it without replaying the uplift.'; \
	print_help_variable 'RADXA_SOURCE=auto|vendor|port' 'Select whether a Radxa integration is a vendor-published source tree or this project'\''s port to an EDK2 base.\nDefault: auto.'; \
	print_help_variable 'RADXA_REF=<ref>' 'For uplift-edk2-release. Resolved Radxa source-port commit from a conflict handoff.'; \
	print_help_variable 'UNOFFICIAL_REF=<ref>' 'For EDK2 or Radxa uplift. Resolved Unofficial source-port commit from a conflict handoff.'; \
	print_help_variable 'WRITE=0|1' 'Permit ref, tag, or policy updates in uplift-edk2-release, uplift-radxa-release, select-unofficial-line, integrate-source-release, import targets, propagation, and tag updates.'; \
	print_help_variable 'ALLOW_REPLACE=0|1' 'Allow a Radxa uplift or source integration to replace an existing manifested source ref deliberately.'; \
	print_help_variable 'MATERIALISE=0|1' 'Flatten Radxa vendor refs before recording source/vendor or source/port refs.\nDefault: 1.'; \
	print_help_variable 'BASE_REF=<ref>' 'Base ref for extract-vendor-delta, or explicit override for import-changes/import-unofficial-commits when automatic inference is ambiguous.'; \
	print_help_variable 'VENDOR_REF=<ref>' 'Vendor ref for extract-vendor-delta.'; \
	print_help_variable 'FROM_REF=<ref>' 'Developer topic branch/ref for import-changes or import-unofficial-commits. Use import-changes for source/cache/**, legacy, or broader source trees.'; \
	print_help_variable 'OUTPUT=<path>' 'Optional extract-vendor-delta metadata output path.'; \
	print_help_variable 'PATCH_OUTPUT=<path>' 'Optional extract-vendor-delta patch output path.'; \
	print_help_variable 'SOURCE_UNOFFICIAL_REF=<ref>' 'Unofficial source branch for import-changes or import-unofficial-commits; defaults to the policy-selected source/unofficial/<line>/current ref.'; \
	print_help_variable 'PROPAGATE_RELEASE_BRANCHES=none|all' 'For import targets. Replay or apply the imported change onto every source/unofficial/edk2-stable* release branch after preparing all candidates safely.\nDefault: none.'; \
	print_help_variable 'UPDATE_RELEASE_TAGS=0|1' 'For import targets, only with PROPAGATE_RELEASE_BRANCHES=all. Move matching source/unofficial/edk2/stable-* tags after all requested release-branch imports succeed. The safer staged workflow is to run make update-release-tags separately after validation.\nDefault: 0.'; \
	print_help_variable 'SOURCE_LIFECYCLE_NORMALISE=off|validate|mirror|exact' 'For import targets and verify-source-lifecycle. Control deterministic overlay/source lifecycle handling when an imported overlay path points at a source file that moved or disappeared in another release branch. validate reports required rewrites without changing the scratch tree; mirror rewrites mirror symlinks only; exact also rewrites exact regular overlay renames.\nDefault: exact.'; \
	print_help_variable 'COMMIT_MESSAGE=<text>' 'For import-changes. Commit message for the extracted patch. Literal \\n sequences become separate git commit -m paragraphs.\nDefault: inherited from the FROM_REF tip commit.'; \
	print_help_variable 'COMMIT_MESSAGE_FILE=<path>' 'For import-changes. Read the imported patch commit message from a file. Mutually exclusive with COMMIT_MESSAGE.'; \
	print_help_variable 'SIGNOFF=0|1' 'For import-changes. Add a Signed-off-by trailer with git commit -s.\nDefault: 0.'; \
	print_help_variable 'CONTINUE=0|1' 'Continue a paused import operation after conflicts are resolved in the scratch tree.'; \
	print_help_variable 'ABORT=0|1' 'Abort a paused import operation and remove its scratch state without moving refs.'; \
	print_help_variable 'ABORT_ALL=0|1' 'For import-changes. Abort all paused import-changes operations and remove their scratch state without moving refs.'; \
	print_help_variable 'OP_ID=<id>' 'Paused import operation ID for CONTINUE=1 or ABORT=1.'; \
	print_help_variable 'IMPORT_TOOL=import-changes|import-unofficial' 'Optional operation namespace for inspect-import-conflicts when OP_ID is ambiguous.'; \
	print_help_variable 'SCRATCH=<path>' 'Optional scratch tree path for inspect-import-conflicts or resolve-conflicts when operating on a tree directly.'; \
	print_help_variable 'REPORT=<path>' 'Optional report path for inspect-import-conflicts SCRATCH mode.'; \
	print_help_variable 'CONFLICT_PATHS=<path[,path...]>' 'Optional logical conflict path filter for resolve-conflicts.'; \
	print_help_variable 'CONFLICT_EDITOR=<command>' 'Editor command for resolve-conflicts.\nDefault: vimdiff -f.'; \
	print_help_variable 'PRESERVE_SYMLINKS=0|1' 'For resolve-conflicts. If the resolved content exactly matches an expanded conflicted symlink target, restore the symlink rather than materialising a regular file.\nDefault: 1.'; \
	print_help_variable 'ALLOW_CONFLICT_MARKERS=0|1' 'For resolve-conflicts. Permit conflict-marker text in a resolved file.\nDefault: 0.'; \
	print_help_variable 'ALLOW_SOURCE_REF_FROM=0|1' 'Maintainer escape hatch allowing FROM_REF=source/unofficial/** with an explicit BASE_REF.\nDefault: 0.'; \
	print_help_variable 'PROMOTE_EXISTING=0|1' 'For EDK2 uplift or promotion. Select an existing reviewed checkpoint without replacing its identity.'; \
	print_help_variable 'RESUME_RADXA_RELEASE=<release>' 'Bind RADXA_REF or UNOFFICIAL_REF to one release in a bulk EDK2 uplift.'; \
	print_help_variable 'UPDATE_CURRENT=0|1' 'For EDK2 uplift or promotion. Move the line tip.\nUplift defaults to 1 for a single active release and to 0 for bulk or historical selections.'; \
	print_help_variable 'UPDATE_POLICY=0|1' 'For EDK2 uplift or promotion. Update the line selection in config/policies.json.\nUplift defaults to 1 for a single active release and to 0 for bulk or historical selections.'; \
	print_help_variable 'SKIP_RENDER=0|1' 'For EDK2 or Radxa uplift. Skip the rendered source-target refresh.\nDefault: 0.'; \
	print_help_variable 'VERIFY=0|1' 'For EDK2 or Radxa uplift. Run verify-build-matrix after rendering.\nDefault: 1.'; \
	print_help_variable 'TARGET_REF=<ref[,ref...]>' 'Optional comma-separated target refs for update-release-tags. Leave unset to check every source/unofficial/edk2-stable* release branch.'; \
	print_section 'Help Targets'; \
	print_help_line 'make extract-vendor-delta-help' 'Show extract-vendor-delta arguments.'; \
	print_help_line 'make uplift-edk2-release-help' 'Show uplift-edk2-release arguments.'; \
	print_help_line 'make integrate-source-release-help' 'Show integrate-source-release arguments.'; \
	print_help_line 'make import-changes-help' 'Show import-changes arguments.'; \
	print_help_line 'make import-unofficial-commits-help' 'Show import-unofficial-commits arguments.'; \
	print_help_line 'make inspect-import-conflicts-help' 'Show inspect-import-conflicts arguments.'; \
	print_help_line 'make resolve-conflicts-help' 'Show resolve-conflicts arguments.'; \
	print_help_line 'make promote-unofficial-compatibility-help' 'Show retained EDK2 compatibility promotion arguments.'; \
	print_help_line 'make promote-unofficial-release-help' 'Show promote-unofficial-release arguments.'; \
	print_help_line 'make update-release-tags-help' 'Show update-release-tags arguments.'

help-dev-verify:
	@$(PRINT_HELP_SHELL_PROLOGUE); \
	print_section 'Rendering and Qualification'; \
	print_help_line 'make render-release-branch' 'Resolve or create a materialised source/cache/release branch.'; \
	print_help_line 'make verify-release-branch' 'Validate a materialised firmware source-target branch.'; \
	print_help_line 'make verify-build-matrix' 'Validate build/source target combinations derived from source refs.'; \
	print_help_line 'make verify-manifest-integrity' 'Validate defaults-expanded tree-ID manifest records.'; \
	print_help_line 'make verify-source-policy' 'Validate shared source-tree policy checks, including overlay symlink rules.'; \
	print_help_line 'make verify-source-lifecycle' 'Validate deterministic overlay/source lifecycle projection across unofficial release branches.'; \
	print_section 'Source Metadata and Integrity'; \
	print_help_line 'make check-ref-integrity' 'Check persistent source refs do not depend on generated cache refs.'; \
	print_help_line 'make check-source-metadata' 'Check source-ref hashes, source-target cache tree IDs, and optionally unofficial release tags for drift.'; \
	print_help_line 'make check-remote-source-coherence' 'Check that the remote source refs and retained compatibility tags match the checked-out build metadata.'; \
	print_help_line 'make prepare-ci-source-refs' 'In an ephemeral CI/act clone, point runner-local refs at exact manifest objects that are already available; never reconstruct or substitute missing commits.'; \
	print_help_line 'make refresh-source-metadata' 'Refresh source-ref hashes and source-target cache tree IDs from current refs.'; \
	print_help_line 'make publish-source-update' 'Atomically publish a committed build metadata update with every pending source ref inferred automatically.'; \
	print_help_line 'make check-identity-integrity' 'Quickly scan build-branch files for path/identity integrity issues.'; \
	print_help_line 'make verify-identity-integrity' 'Deep-scan build-branch files, commit metadata, and persistent source refs for path/identity integrity issues.'; \
	print_help_line 'make check-vendor-workflow-drift' 'Detect vendor .github/workflows changes that may need porting to the build branch CI.'; \
	print_help_line 'make refresh-vendor-workflow-baseline' 'Record reviewed vendor workflow snapshots after relevant CI changes are ported.'; \
	print_help_line 'make check-upstream-versions' 'Check recorded source refs and tooling pins against external upstream/vendor remotes.'; \
	print_subtitle 'Variables:'; \
	print_help_variable 'RELEASE=<source-target>' 'Firmware source-target name for render-release-branch and verify-release-branch.'; \
	print_help_variable 'FROM_REF=<ref>' 'Source ref for verify-source-lifecycle projection.\nDefault: the policy-selected source/unofficial/<line>/current ref.'; \
	print_help_variable 'TARGET_REF=<ref[,ref...]>' 'Optional comma-separated target refs for verify-source-lifecycle. Leave unset to check every source/unofficial/edk2-stable* release branch.'; \
	print_help_variable 'REF=<ref>' 'Optional source ref for verify-source-policy.'; \
	print_help_variable 'PERSIST=0|1' 'For render-release-branch: create or verify a named source/cache/release branch. Without PERSIST=1, build targets use existing refs or cached detached worktrees and do not create a Git cache branch.'; \
	print_help_variable 'REBUILD=0|1' 'Regenerate a rendered firmware source target from its render plan instead of reusing an existing ref.'; \
	print_help_variable 'FORCE=0|1' 'Allow an explicitly requested ref replacement or install overwrite after the target-specific safety checks pass. For publish-source-update, skip the Orion commit identity check.'; \
	print_help_variable 'WORKTREE=<path>' 'Existing rendered worktree to use for verify-release-branch history checks.'; \
	print_help_variable 'SOURCE_LIFECYCLE_NORMALISE=off|validate|mirror|exact' 'For verify-source-lifecycle. Control deterministic overlay/source lifecycle handling when an imported overlay path points at a source file that moved or disappeared in another release branch.\nDefault: exact.'; \
	print_help_variable 'SCAN_COMMITS=0|1' 'Legacy override for scripts/ci/check_identity_integrity.py. The make check-identity-integrity target is intentionally quick; use make verify-identity-integrity for the full source-ref and commit scan.'; \
	print_help_variable 'SCAN_SOURCE_REFS=0|1' 'Legacy override for scripts/ci/check_identity_integrity.py. The make check-identity-integrity target is intentionally quick; use make verify-identity-integrity for the full source-ref and commit scan.'; \
	print_help_variable 'REVIEWED=0|1' 'For refresh-vendor-workflow-baseline. Confirm vendor workflow changes were reviewed and relevant build-branch CI updates were ported.'; \
	print_help_variable 'UPSTREAM_VERSION_MODE=advisory|policy|strict' 'Version-check failure mode. advisory never fails on stale remotes; policy fails checks marked strict; strict fails stale or unavailable non-advisory checks while still reporting advisory drift.\nDefault: policy.'; \
	print_help_variable 'UPSTREAM_VERSION_ONLY=<id[,id...]>' 'Optional comma-separated source IDs, or source:release/source:commits comparison IDs, for check-upstream-versions.'; \
	print_help_variable 'UPSTREAM_VERSION_FORMAT=text|github|json' 'Upstream versions output format. github emits workflow annotations and a job summary table when available.\nDefault: text.'; \
	print_help_variable 'UPSTREAM_VERSION_SNAPSHOT=<path>' 'Offline remote-ref snapshot for upstream version tests.\nDefault: unset.'; \
	print_help_variable 'WRITE=0|1' 'For refresh-source-metadata. Required before config metadata or requested release tags are updated.\nDefault: 0.'; \
	print_help_variable 'RENDER_GENERATED=0|1' 'For check-source-metadata and refresh-source-metadata. Re-render generated source/cache/release entries whose tree cannot be derived directly from retained source refs. Use 1 for full post-rewrite cache regeneration.\nDefault: 0.'; \
	print_help_variable 'UPDATE_RELEASE_TAGS=0|1' 'For check-source-metadata and refresh-source-metadata. Include refs/tags/source/unofficial/edk2/stable-* in the check or refresh.\nDefault: 0.'; \
	print_help_variable 'SOURCE_REFS=<ref[,ref...]>' 'For publish-source-update. Optional additional source branches or tags; pending refs are inferred automatically.'; \
	print_help_variable 'REMOTE=<name>' 'For publish-source-update. Git remote to update.\nDefault: origin.'; \
	print_section 'Help Targets'; \
	print_help_line 'make render-release-branch-help' 'Show render-release-branch arguments.'; \
	print_help_line 'make verify-release-branch-help' 'Show verify-release-branch arguments.'; \
	print_help_line 'make verify-build-matrix-help' 'Show verify-build-matrix arguments.'; \
	print_help_line 'make verify-source-policy-help' 'Show verify-source-policy arguments.'; \
	print_help_line 'make verify-source-lifecycle-help' 'Show verify-source-lifecycle arguments.'; \
	print_help_line 'make check-ref-integrity-help' 'Show check-ref-integrity arguments.'; \
	print_help_line 'make check-source-metadata-help' 'Show check-source-metadata arguments.'; \
	print_help_line 'make check-remote-source-coherence-help' 'Show remote source-coherence arguments.'; \
	print_help_line 'make refresh-source-metadata-help' 'Show refresh-source-metadata arguments.'; \
	print_help_line 'make check-identity-integrity-help' 'Show check-identity-integrity arguments.'; \
	print_help_line 'make verify-identity-integrity-help' 'Show verify-identity-integrity arguments.'; \
	print_help_line 'make check-vendor-workflow-drift-help' 'Show check-vendor-workflow-drift arguments.'; \
	print_help_line 'make check-upstream-versions-help' 'Show check-upstream-versions arguments.'; \
	print_help_line 'make publish-source-update-help' 'Show publish-source-update arguments.'

help-dev-maintenance:
	@$(PRINT_HELP_SHELL_PROLOGUE); \
	print_section 'Minimised Repository'; \
	print_help_line 'make create-minimised-clone' 'Create a bare repo containing only build plus required non-cache source refs and tags.'; \
	print_help_line 'make verify-minimised-clone' 'Create and clone a minimised repository, then verify that it can render the default source target.'; \
	print_subtitle 'Variables:'; \
	print_help_variable 'DIR=<path>' 'Destination directory for create-minimised-clone, or optional workspace directory for verify-minimised-clone.'; \
	print_help_variable 'KEEP=0|1' 'Keep the temporary verification workspace created by verify-minimised-clone.\nDefault: 0.'; \
	print_help_variable 'REPACK=0|1' 'Repack the destination produced by create-minimised-clone.\nDefault: 1.'; \
	print_section 'Cache and Reports'; \
	print_help_line 'make ref-report' 'Report required source refs, generated cache refs, and ref namespace issues.'; \
	print_help_line 'make cleanup-report' 'Report generated cache refs and cautious clean-up guidance.'; \
	print_help_line 'make prune' 'Report generated source/cache refs, or delete them with DELETE=1 after safety checks.'; \
	print_subtitle 'Variables:'; \
	print_help_variable 'DELETE=0|1' 'Allow make prune to delete verified source/cache refs.\nDefault: 0.'; \
	print_section 'Local GitHub Actions'; \
	print_help_line 'make gha-act-list' 'List GitHub Actions workflows and jobs through a repo-local act wrapper.'; \
	print_help_line 'make gha-act-dry-run' 'Dry-run a selected GitHub Actions workflow through act.'; \
	print_help_line 'make gha-act-run' 'Execute a selected GitHub Actions workflow through act.'; \
	print_subtitle 'Variables:'; \
	print_help_variable 'ACT_WORKFLOW=.github/workflows/<file>.yaml' 'Workflow file to list, dry-run, or execute through the local act wrapper. Optional for gha-act-list.'; \
	print_help_variable 'ACT_EVENT=workflow_dispatch|push|pull_request|schedule' 'Event name passed to act for gha-act-dry-run and gha-act-run.\nDefault: workflow_dispatch.'; \
	print_help_variable 'ACT_JOB=<job-id>' 'Optional act job filter.'; \
	print_help_variable 'ACT_MATRIX=<name:value>' 'Optional single act matrix filter, for example board:O6.'; \
	print_help_variable 'ACT_SECRET_FILE=<path>' 'Optional act --secret-file path for local workflow runs.'; \
	print_help_variable 'ACT_EXTRA_ARGS=<args>' 'Additional raw flags appended to act.'; \
	print_help_variable 'ACT_CONCURRENT_JOBS=<count>' 'Maximum number of top-level local act jobs to run concurrently. Keep this at 1 when workflows contain their own parallel firmware matrices; increase only when host CPU, memory, and disk capacity can sustain the multiplied workload.\nDefault: 1.'; \
	print_help_variable 'ACT_CONTAINER_ARCH=auto|<platform>' 'Container architecture used by act. auto selects linux/arm64 on arm64 hosts and linux/amd64 on x86_64 hosts.\nDefault: auto.'; \
	print_help_variable 'ACT_RUNNER_IMAGE=<image>' 'Runner image mapped to ubuntu-latest.\nDefault: ghcr.io/catthehacker/ubuntu:act-24.04-20260815.'; \
	print_help_variable 'ACT_ALLOW_REMOTE_REF_DRIFT=0|1' 'Permit an explicitly non-equivalent local act run when checked-out source metadata is not yet published. The default fails before act so a local success cannot mask remote source-ref drift.\nDefault: 0.'; \
	print_help_note 'Use ACT_JOB or ACT_MATRIX to narrow a local run; use ACT_EXTRA_ARGS for additional act options.'; \
	print_section 'Documentation'; \
	print_help_line 'make docs-build' 'Build product docs. DOCS_BUILD_MODE=auto uses host tools when available and otherwise delegates to the internal docs container workflow.'; \
	print_subtitle 'Variables:'; \
	print_help_variable 'DOCS_BUILD_MODE=auto|host|container' 'Documentation build environment. auto uses host tools when available and the docs container otherwise.\nDefault: auto.'; \
	print_section 'Quality'; \
	print_help_line 'make test' 'Run build-branch tests in the quality container.'; \
	print_help_line 'make test-local' 'Run the self-contained build-branch test gate directly on the host.'; \
	print_help_line 'make lint' 'Run JSON, YAML, Markdown, shell, and Python linting in the quality container.'; \
	print_subtitle 'Variables:'; \
	print_help_variable 'QUALITY_IMAGE=<name>' 'Container image tag used by make test and make lint.\nDefault: edk2-cix-build-quality:latest.'; \
	print_section 'Common Variables'; \
	print_help_variable 'V=0|1' 'Verbosity. V=0 is concise; V=1 shows script/build detail.\nDefault: 0.'; \
	print_help_variable 'DEBUG_ALLOW_LARGE_IMAGE=0|1' 'Non-default DEBUG_PRINT_ERROR_LEVEL values or all-category DEBUG_VERBOSE logging can exceed the original BL33 slot and fail without this opt-in. Permit audited extra space for offline custom full images only (no update kit or OTA, do not flash); size and signature checks remain mandatory. Default: 0.'; \
	print_help_variable 'DEBUG=0|1' 'Show tooling tracebacks and unfiltered EDK2 diagnostics; does not enable firmware DEBUG logging.\nDefault: 0.'; \
	print_section 'Help Targets'; \
	print_help_line 'make create-minimised-clone-help' 'Show create-minimised-clone arguments.'; \
	print_help_line 'make verify-minimised-clone-help' 'Show verify-minimised-clone arguments.'; \
	print_help_line 'make prune-help' 'Show prune arguments.'; \
	print_help_line 'make ref-report-help' 'Show ref-report arguments.'; \
	print_help_line 'make cleanup-report-help' 'Show cleanup-report arguments.'

.PHONY: help-debug
help-debug:
	@RELEASE="$(RELEASE)" DEBUG="$(DEBUG)" $(PYTHON) scripts/build/help_debug.py

help-source-targets:
	@DEBUG="$(DEBUG)" $(PYTHON) scripts/build/help_cache.py --print-source-targets

firmware:
	@set -eu; \
	printf '[profile] Resolving firmware profile: %s\n' "$(or $(PROFILE),<default>)" >&2; \
	if [ "$(FIRST_OUTPUT_PROBE)" = "1" ]; then exit 0; fi; \
	eval "$$(DEBUG="$(DEBUG)" $(PYTHON) scripts/build_profiles.py \
		--profile "$(PROFILE)" \
		--release "$(RELEASE)" \
		--artefact-mode "$(if $(filter file default undefined,$(origin ARTEFACT_MODE)),,$(ARTEFACT_MODE))" \
		--firmware-target "$(FIRMWARE_TARGET)" \
		--enable-firmware-fixes "$(ENABLE_FIRMWARE_FIXES)" \
		--cix-release "$(CIX_RELEASE)" \
		--custom-option "ENABLE_CORE_ORDER=$(ENABLE_CORE_ORDER)" \
		--custom-option "ENABLE_EXPERIMENTAL_UEFI_SETTINGS=$(ENABLE_EXPERIMENTAL_UEFI_SETTINGS)" \
		--custom-option "DEBUG_ON_UART3=$(DEBUG_ON_UART3)" \
		--custom-option "UART3_ENABLE=$(UART3_ENABLE)" \
		--custom-option "DEBUG_VERBOSE=$(DEBUG_VERBOSE)" \
		--custom-option "ENABLE_TF_A_FIXES=$(ENABLE_TF_A_FIXES)" \
		--custom-option "DEBUG_PRINT_ERROR_LEVEL=$(DEBUG_PRINT_ERROR_LEVEL)")"; \
	if [ "$$PROFILE_BUILD_KIND" = "deterministic-replay" ]; then \
		[ -z "$(ORION_OPTION_SUFFIX)" ] || { echo "[build] Exact replay requires auto network, UNDI, driver, ECC, TF_A and emulator selectors and ENABLE_EXT4=false, ENABLE_DEVICETREE=true" >&2; exit 2; }; \
		[ "$(SFH)" = vendor ] || { echo "[build] Exact vendor replay requires SFH=vendor" >&2; exit 2; }; \
		printf '%s\n' \
			"[profile] Exact upstream replay: Radxa $$PROFILE_REPLAY_VERSION; source $$PROFILE_RELEASE; firmware fixes disabled." \
			'[profile] The published package will be downloaded when it is not already cached and the rebuilt payload will be compared byte for byte.' \
			'[profile] To build the latest maintained source stack instead, run: make PROFILE=latest' >&2; \
		$(MAKE) --no-print-directory deterministic-replay \
			REPLAY_VERSION="$$PROFILE_REPLAY_VERSION" \
			REPLAY_SOURCE_TARGET="$$PROFILE_RELEASE" \
			FIRMWARE_BOARD="$(FIRMWARE_BOARD)" \
			FIRMWARE_TARGET=RELEASE; \
		printf '[profile] Byte-identical Radxa %s upstream replay succeeded for %s.\n' \
			"$$PROFILE_REPLAY_VERSION" "$(FIRMWARE_BOARD)" >&2; \
	else \
		printf '%s\n' \
			"[profile] Latest source build: $$PROFILE_RELEASE" \
			"[profile] Early boot: $$(if [ -n "$$PROFILE_CIX_EARLY_BOOT_RELEASE" ]; then printf 'source-built CIX %s' "$$PROFILE_CIX_EARLY_BOOT_RELEASE"; elif [ "$(ORION_TFA)" = unofficial ]; then printf 'maintained TF-A with vendor early boot and OP-TEE'; else printf 'selected vendor payloads'; fi); firmware fixes: $$PROFILE_ENABLE_FIRMWARE_FIXES." \
			'[profile] This is a current-source build and is not expected to be byte-identical to a published Radxa image.' >&2; \
		$(MAKE) --no-print-directory build \
			RELEASE="$$PROFILE_RELEASE" \
			ARTEFACT_MODE="$$PROFILE_ARTEFACT_MODE" \
			CIX_RELEASE="$$PROFILE_CIX_EARLY_BOOT_RELEASE" \
			ENABLE_TF_A_FIXES="$(ENABLE_TF_A_FIXES)" \
			ENABLE_FIRMWARE_FIXES="$$PROFILE_ENABLE_FIRMWARE_FIXES"; \
		printf '[profile] Latest source build succeeded for %s; firmware fixes: %s.\n' \
			"$(FIRMWARE_BOARD)" "$$PROFILE_ENABLE_FIRMWARE_FIXES" >&2; \
	fi

BUILD_VARIABLE_ENV = $(ORION_OPTION_ARGS) SFH="$(SFH)" DEBUG="$(DEBUG)" RELEASE="$(RELEASE)" V="$(V)" SIGNING_CERT_SOURCE_DIR="$(SIGNING_CERT_SOURCE_DIR)" ARTEFACT_MODE="$(ARTEFACT_MODE)" FIRMWARE_BOARD="$(FIRMWARE_BOARD)" FIRMWARE_PRODUCT="$(FIRMWARE_PRODUCT)" FIRMWARE_TARGET="$(FIRMWARE_TARGET)" FIRMWARE_DISTRO="$(FIRMWARE_DISTRO)" FIRMWARE_VALIDATE_ON_BUILD="$(FIRMWARE_VALIDATE_ON_BUILD)" BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" ENABLE_FIRMWARE_FIXES="$(ENABLE_FIRMWARE_FIXES)" ENABLE_CORE_ORDER="$(ENABLE_CORE_ORDER)" ENABLE_EXPERIMENTAL_UEFI_SETTINGS="$(ENABLE_EXPERIMENTAL_UEFI_SETTINGS)" DEBUG_ON_UART3="$(DEBUG_ON_UART3)" UART3_ENABLE="$(UART3_ENABLE)" DEBUG_VERBOSE="$(DEBUG_VERBOSE)" DEBUG_PRINT_ERROR_LEVEL="$(DEBUG_PRINT_ERROR_LEVEL)" FORCE_DEBUG_BUILD="$(FORCE_DEBUG_BUILD)" DEBUG_ALLOW_LARGE_IMAGE="$(DEBUG_ALLOW_LARGE_IMAGE)" CIX_RELEASE="$(CIX_RELEASE)" STMM="$(STMM)" STMM_SERVICES="$(STMM_SERVICES)" ENABLE_TF_A_FIXES="$(ENABLE_TF_A_FIXES)" FORCE="$(FORCE)"

# Hybrid StandaloneMM admits the single O6 DSC in the raw source Makefile.
DELEGATED_BUILD_ARGS = $(ORION_OPTION_ARGS) SFH="$(SFH)" $$sfh_make_args $(if $(filter custom,$(or $(ARTEFACT_MODE),custom)),FIRMWARE_REBUILD_RELEASE="$$release_label" FIRMWARE_REBUILD_BUILD_COMMIT="$(shell git rev-parse HEAD)") V="$(V)" DEBUG="$(DEBUG)" ARTEFACT_MODE="$(ARTEFACT_MODE)" FIRMWARE_BOARD="$(FIRMWARE_BOARD)" FIRMWARE_PRODUCT="$(FIRMWARE_PRODUCT)" FIRMWARE_TARGET="$(FIRMWARE_TARGET)" FIRMWARE_DISTRO="$(FIRMWARE_DISTRO)" FIRMWARE_VALIDATE_ON_BUILD="$(FIRMWARE_VALIDATE_ON_BUILD)" BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" ENABLE_FIRMWARE_FIXES="$(ENABLE_FIRMWARE_FIXES)" ENABLE_CORE_ORDER="$(ENABLE_CORE_ORDER)" ENABLE_EXPERIMENTAL_UEFI_SETTINGS="$(ENABLE_EXPERIMENTAL_UEFI_SETTINGS)" DEBUG_ON_UART3="$(DEBUG_ON_UART3)" UART3_ENABLE="$(UART3_ENABLE)" DEBUG_VERBOSE="$(DEBUG_VERBOSE)" DEBUG_PRINT_ERROR_LEVEL="$(DEBUG_PRINT_ERROR_LEVEL)" FORCE_DEBUG_BUILD="$(FORCE_DEBUG_BUILD)" DEBUG_ALLOW_LARGE_IMAGE="$(DEBUG_ALLOW_LARGE_IMAGE)" CIX_RELEASE="$(CIX_RELEASE)" STMM="$(STMM)" STMM_SERVICES="$(STMM_SERVICES)" ENABLE_TF_A_FIXES="$(ENABLE_TF_A_FIXES)" $(if $(filter unofficial,$(strip $(STMM))),DSC="edk2-platforms/Platform/Radxa/Orion/O6/O6.dsc")

define check_bootloader1
$(PYTHON) scripts/build/validate_bootloader1.py --worktree "$$wt" --phase "$(1)" --build-target "$(2)" --artefact-mode "$(3)" --cix-release "$(4)" --board "$(FIRMWARE_BOARD)" --firmware-target "$(FIRMWARE_TARGET)"
endef

# Verify raw stage inputs here. The installer binds each exported full/OTA file
# to those verified bytes without scanning payloads from earlier invocations.
define check_firmware_chain
$(if $(filter custom,$(3)),$(PYTHON) scripts/validate_firmware_chain.py --worktree "$$wt" --phase "$(1)" --build-target "$(if $(filter buildbox-firmware-stage,$(2)),buildbox-firmware-build,$(2))" --artefact-mode "$(3)" --cix-release "$(4)" --board "$(FIRMWARE_BOARD)" --firmware-target "$(FIRMWARE_TARGET)" --allow-large-bl33 "$(if $(filter build-all buildbox-zip buildbox-targz,$(2)),0,$(or $(DEBUG_ALLOW_LARGE_IMAGE),0))",:)
endef

BUILDBOX_RUNNER ?= scripts/run_in_buildbox.sh

define finish_locked_stage
	$(BUILD_VARIABLE_ENV) INSTALL_SOURCE="$(INSTALL_SOURCE)" $(PYTHON) scripts/build/install_release_payload.py \
		--worktree "$$wt" --stage "$$ORION_STAGE_DIR" --release "$$release_label" \
		--dist-root "$(BUILD_DIST_ROOT)" \
		$(if $(filter install,$(LOCKED_INSTALL)),--install-root "$(INSTALL_ROOT)" $(if $(filter 1,$(FORCE)),--force),)
endef

define run_release_make
	@set -e; \
	printf '[build] Resolving source target for %s\n' "$(or $(2),$(1))" >&2; \
	if [ "$(FIRST_OUTPUT_PROBE)" = "1" ]; then exit 0; fi; \
	release_label="$(RELEASE)"; \
	if [ -z "$$release_label" ]; then release_label="$$(DEBUG="$(DEBUG)" $(PYTHON) scripts/build/help_cache.py --print-default-release 2>/dev/null || printf '%s' '<default source target>')"; fi; \
	printf '[build] Preparing release worktree: %s\n' "$$release_label" >&2; \
	$(BUILD_VARIABLE_ENV) $(PYTHON) scripts/build/validate_build_variables.py --target "$(or $(2),$(1))"; \
	wt="$$(DEBUG="$(DEBUG)" RELEASE="$(RELEASE)" V="$(V)" $(PYTHON) scripts/build/render_release_branch.py --ensure-worktree --print-worktree --v "$(V)")"; \
	EDK2_CIX_FIRMWARE_ROOT="$$wt" $(BUILDBOX_RUNNER) --check-workspace; \
	scripts/with_repo_lock.sh --workspace="$$wt" $(MAKE) --no-print-directory __locked-release-make \
	        LOCKED_WORKTREE="$$wt" LOCKED_RELEASE_LABEL="$$release_label" LOCKED_BUILD_TARGET="$(1)" LOCKED_INSTALL="$(2)"
endef

.PHONY: __locked-release-make
__locked-release-make:
	@set -e; \
	wt="$(LOCKED_WORKTREE)"; \
	release_label="$(LOCKED_RELEASE_LABEL)"; \
	scripts/with_repo_lock.sh --workspace="$$wt" --held; \
	unset ORION_STAGE_DIR; \
	if [ "$(LOCKED_BUILD_TARGET)" = buildbox-firmware-stage ]; then \
		mkdir -p "$$wt/dist"; \
		ORION_STAGE_DIR="$$(mktemp -d "$$wt/dist/.orion-XXXXXXXX")"; \
		export ORION_STAGE_DIR; \
		trap 'rm -rf -- "$$ORION_STAGE_DIR"' EXIT; \
	fi; \
	ci_render_commit=; \
	if [ "$(CI_FIRMWARE_EVIDENCE)" = 1 ]; then \
		ci_render_commit="$$(git -C "$$wt" rev-parse --verify HEAD)"; \
		$(PYTHON) scripts/build/render_release_branch.py --check-ci-worktree "$$wt"; \
		for prior in "$$wt/src/Build/$(FIRMWARE_BOARD)/$(FIRMWARE_TARGET)_"*/cix_flash_all.bin; do \
			test ! -e "$$prior" || { echo "CI firmware requires a fresh build output: $$prior" >&2; exit 1; }; \
		done; \
	fi; \
	$(call check_bootloader1,inputs,$(LOCKED_BUILD_TARGET),$(or $(ARTEFACT_MODE),custom),$(CIX_RELEASE)); \
	$(call check_firmware_chain,inputs,$(LOCKED_BUILD_TARGET),$(or $(ARTEFACT_MODE),custom),$(CIX_RELEASE)); \
	signing_cert_arg="$$(DEBUG="$(DEBUG)" SIGNING_CERT_SOURCE_DIR="$(SIGNING_CERT_SOURCE_DIR)" V="$(V)" $(PYTHON) scripts/build/prepare_release_worktree.py --worktree "$$wt" --print-make-arg --v "$(V)")"; \
	cache_root="$(FIRMWARE_CACHE_ROOT)"; \
	mkdir -p "$$cache_root"; \
	cache_root="$$(cd "$$cache_root" && pwd -P)"; \
	buildbox_root="$$cache_root/buildbox-source"; \
	container_cache_root="/hosttmp"; \
	printf '[build] Starting %s: board=%s target=%s release=%s\n' "$(LOCKED_BUILD_TARGET)" "$(FIRMWARE_BOARD)" "$(FIRMWARE_TARGET)" "$$release_label" >&2; \
	if [ "$(SFH)" = source ] && [ -f "$$wt/scripts/acpica.py" ]; then \
		ACPICA_IDENTITY="$$($(PYTHON) scripts/acpica.py --resolve)"; export ACPICA_IDENTITY; \
	fi; \
	sfh_make_args=; \
	if [ "$(SFH)" = source ]; then \
		sfh_dir="$$(mktemp -d "$$cache_root/sfh.XXXXXXXX")"; \
		trap 'rm -rf -- "$$sfh_dir"' EXIT; \
		$(PYTHON) scripts/build/stage_sfh.py "$$sfh_dir/source"; \
		sfh_build_dir="/hostcache/$${sfh_dir##*/}"; \
		EDK2_CIX_FIRMWARE_ROOT="$$wt" EDK2_CIX_HOST_TMPDIR="$$buildbox_root" \
		EDK2_CIX_HOST_OUTPUT_ROOT="$$cache_root" EDK2_CIX_BUILD_LOCK_ROOT="$$buildbox_root/locks" \
		EDK2_CIX_BUILDBOX_NAME_FILE="$$buildbox_root/buildbox-name" \
		EDK2_CIX_BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" EDK2_CIX_BUILDBOX_IMAGE_OVERRIDE="$(BUILDBOX_IMAGE)" \
		EDK2_CIX_FIRMWARE_DISTRO="$(or $(FIRMWARE_DISTRO),trixie)" EDK2_CIX_SOURCE_SFH=1 \
		EDK2_CIX_BUILDBOX_IMAGE="$(if $(BUILDBOX_IMAGE),$(BUILDBOX_IMAGE),mcr.microsoft.com/devcontainers/base:$(or $(FIRMWARE_DISTRO),trixie))" \
		$(BUILDBOX_RUNNER) $(MAKE) --no-print-directory -C "$$sfh_build_dir/source" O="$$sfh_build_dir"; \
		$(PYTHON) scripts/build/validate_sfh.py --payload "$$sfh_dir/sfh_fw.bin" >/dev/null; \
		sfh_sha="$$(sha256sum "$$sfh_dir/sfh_fw.bin" | cut -d' ' -f1)"; \
		sfh_make_args="SFH_PAYLOAD=$$sfh_build_dir/sfh_fw.bin SFH_PAYLOAD_SHA256=$$sfh_sha"; \
	fi; \
	if [ "$(V)" = "1" ]; then printf '[build] Delegating %s to %s\n' "$(LOCKED_BUILD_TARGET)" "$$wt" >&2; fi; \
	EDK2_CIX_FIRMWARE_ROOT="$$wt" \
	EDK2_CIX_HOST_TMPDIR="$$buildbox_root" \
	EDK2_CIX_HOST_OUTPUT_ROOT="$$cache_root" \
	EDK2_CIX_BUILD_LOCK_ROOT="$$buildbox_root/locks" \
	EDK2_CIX_BUILDBOX_NAME_FILE="$$buildbox_root/buildbox-name" \
	EDK2_CIX_BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" \
	EDK2_CIX_BUILDBOX_IMAGE_OVERRIDE="$(BUILDBOX_IMAGE)" \
	EDK2_CIX_FIRMWARE_DISTRO="$(or $(FIRMWARE_DISTRO),trixie)" \
	EDK2_CIX_BUILDBOX_IMAGE="$(if $(BUILDBOX_IMAGE),$(BUILDBOX_IMAGE),mcr.microsoft.com/devcontainers/base:$(or $(FIRMWARE_DISTRO),trixie))" \
	$(BUILDBOX_RUNNER) $(MAKE) --no-print-directory $(patsubst buildbox-%,%,$(LOCKED_BUILD_TARGET)) $(DELEGATED_BUILD_ARGS) $$signing_cert_arg \
		$(if $(filter buildbox-firmware-stage,$(LOCKED_BUILD_TARGET)),FIRMWARE_STAGE_ROOT='$$(REPO_ROOT)/dist/'"$${ORION_STAGE_DIR##*/}"'/edk2/radxa/$$(FIRMWARE_PRODUCT)/$$(FIRMWARE_VERSION)/$$(FIRMWARE_LAYOUT_RELATIVE_LEAF)',) \
		BUILDBOX_HOST_TMPDIR="$$buildbox_root" \
		BUILDBOX_CONTAINER_TMPDIR="$$container_cache_root" \
		CCACHE_DIR="$$container_cache_root/ccache" \
		CCACHE_WRAPPER_ROOT="$$container_cache_root/ccache-toolchain" \
		CIX_RELEASE_CACHE_ROOT="$$container_cache_root/cix-release" \
		FIPTOOL_DISTRO_STAMP="$$container_cache_root/fiptool/.buildbox-distro" \
		BUILD_LOG_ROOT="/hostcache/build-logs" \
		FIRMWARE_VALIDATION_REPORT_ROOT="/hostcache/build-validation"; \
	$(call check_bootloader1,outputs,$(LOCKED_BUILD_TARGET),$(or $(ARTEFACT_MODE),custom),$(CIX_RELEASE)); \
	$(call check_firmware_chain,outputs,$(LOCKED_BUILD_TARGET),$(or $(ARTEFACT_MODE),custom),$(CIX_RELEASE)); \
	fixes_suffix=; \
	case "$$(printf '%s' "$(strip $(ENABLE_FIRMWARE_FIXES))" | tr '[:upper:]' '[:lower:]')" in 1|true|yes|on) fixes_suffix=+fixes;; esac; \
	DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/build/mirror_build_outputs.py \
		--repo-root "$(CURDIR)" \
		--worktree "$$wt" \
		--dist-root "$(BUILD_DIST_ROOT)" \
		--release "$$release_label" \
		--build-target "$(LOCKED_BUILD_TARGET)" \
		--ci-render-commit "$$ci_render_commit" \
		--board "$(FIRMWARE_BOARD)" \
		--firmware-target "$(FIRMWARE_TARGET)" \
		--artefact-mode "$(or $(ARTEFACT_MODE),custom)$$fixes_suffix$(if $(strip $(CIX_RELEASE)),+cix_$(if $(filter unofficial,$(CIX_RELEASE)),unofficial,1.2)$(if $(filter 1 true yes on,$(call orion_lower,$(ENABLE_TF_A_FIXES))),+tf_a_fixes))$(if $(filter unofficial,$(STMM)),+stmm_unofficial,)$(if $(filter source,$(STMM_SERVICES)),+source_services,)$(if $(filter source,$(SFH)),+source_sfh,)$(ORION_OPTION_SUFFIX)" \
		--v "$(V)"; \
	if [ -n "$(EMULATOR_AFTER_BUILD)" ]; then \
		[ "$(LOCKED_BUILD_TARGET)" = buildbox-firmware-build ] && [ "$(FIRMWARE_BOARD)" = O6 ] && [ -z "$(CIX_RELEASE)$(filter unofficial,$(ORION_TFA))" ] || { \
			echo '[emulator] Post-build validation requires an O6 build with the vendor trusted firmware' >&2; exit 2; }; \
		set -- "$$wt/src/Build/$(FIRMWARE_BOARD)/$(FIRMWARE_TARGET)_"*/cix_flash_all.bin; \
		[ "$$#" = 1 ] && [ -f "$$1" ] || { echo '[emulator] Expected one full SPI image' >&2; exit 2; }; \
		digest="$$(sha256sum "$$1" | cut -d' ' -f1)"; \
		$(PYTHON) scripts/ci/qualify_firmware_emulator.py --cache "$$cache_root/sky1emu" \
		    --image "$$1" --sha256 "$$digest" --profile "$(EMULATOR_AFTER_BUILD)"; \
	fi; \
	$(if $(filter buildbox-firmware-stage,$(LOCKED_BUILD_TARGET)),$(finish_locked_stage),:)

build:
	$(call run_release_make,buildbox-firmware-build)

build-all:
	$(call run_release_make,build-all)

# Serialize callers sharing the replay cache while the retained Makefile
# continues to acquire its own workspace lock.
deterministic-replay rolling-bookworm-replay:
	@set -eu; \
	[ -z "$(ORION_OPTION_SUFFIX)" ] || { echo "[build] Exact replay requires auto network, UNDI, driver, ECC, TF_A and emulator selectors and ENABLE_EXT4=false, ENABLE_DEVICETREE=true" >&2; exit 2; }; \
	[ "$(SFH)" = vendor ] || { echo "[build] Exact vendor replay requires SFH=vendor" >&2; exit 2; }; \
	printf '[replay] Preparing replay-capable source target: %s\n' "$(REPLAY_SOURCE_TARGET)" >&2; \
	if [ "$(FIRST_OUTPUT_PROBE)" = "1" ]; then exit 0; fi; \
	if [ -n "$(REPLAY_WORKTREE_FILE)" ]; then : >"$(REPLAY_WORKTREE_FILE)"; fi; \
	namespace="$${EDK2_CIX_WORKTREE_NAMESPACE:-}"; \
	cache_root="$(FIRMWARE_CACHE_ROOT)"; \
	mkdir -p "$$cache_root"; \
	cache_root="$$(cd "$$cache_root" && pwd -P)"; \
	buildbox_root="$$cache_root/buildbox-replay"; \
	report_root="$$cache_root/build-validation"; \
	if [ "$@" = rolling-bookworm-replay ]; then \
		if [ "$(or $(strip $(FIRMWARE_DISTRO)),bookworm)" != bookworm ]; then \
			printf '%s\n' '[replay] rolling-bookworm-replay requires Bookworm.' >&2; exit 2; \
		fi; \
		if [ "$(REPLAY_DOWNLOAD)" = 0 ] && [ -z "$(REPLAY_INPUT)" ]; then \
			printf '%s\n' '[replay] rolling-bookworm-replay requires a published payload via REPLAY_INPUT or download.' >&2; exit 2; \
		fi; \
		namespace="rolling-bookworm$${namespace:+-$$namespace}"; \
		buildbox_root="$$cache_root/buildbox-replay-rolling-bookworm"; \
		report_root="$$buildbox_root/build-validation"; \
	fi; \
	replay_input="$(REPLAY_INPUT)"; \
	replay_build_options="$(REPLAY_BUILD_OPTIONS)"; \
	replay_build_date="$(REPLAY_BUILD_DATE)"; \
	replay_version="$(REPLAY_VERSION)"; \
	mkdir -p "$$buildbox_root" "$$cache_root/replay/downloads"; \
	wt="$$(EDK2_CIX_WORKTREE_NAMESPACE="$$namespace" DEBUG="$(DEBUG)" RELEASE="$(REPLAY_SOURCE_TARGET)" V="$(V)" $(PYTHON) scripts/build/render_release_branch.py --ensure-worktree --print-worktree --v "$(V)")"; \
	if [ -n "$(REPLAY_WORKTREE_FILE)" ]; then printf '%s\n' "$$wt" >"$(REPLAY_WORKTREE_FILE)"; fi; \
	if [ "$(REPLAY_CHECK_BASELINES)" = 1 ]; then $(PYTHON) "$$wt/scripts/test_offline_audit_baselines.py"; fi; \
	$(call check_bootloader1,inputs,deterministic-replay,upstream,) $(if $(strip $(REPLAY_BL1_REPORT)),--report "$(REPLAY_BL1_REPORT)"); \
	if [ -n "$$replay_input" ]; then \
		replay_input="$$( $(PYTHON) -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).expanduser().resolve())' "$$replay_input" )"; \
	elif [ "$(REPLAY_DOWNLOAD)" != "0" ]; then \
		release_json="$$cache_root/replay/release-$$replay_version.json"; \
		printf '[replay] Resolving release %s from %s\n' "$$replay_version" "$(REPLAY_UPSTREAM_REPOSITORY)" >&2; \
		$(PYTHON) scripts/build/resolve_release_asset.py \
			--github-repository "$(REPLAY_UPSTREAM_REPOSITORY)" \
			--tag "$$replay_version" \
			>"$$release_json"; \
		asset_name="$$( $(PYTHON) -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))[sys.argv[2]])' "$$release_json" asset_name )"; \
		asset_url="$$( $(PYTHON) -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))[sys.argv[2]])' "$$release_json" asset_download_url )"; \
		if [ -z "$$asset_url" ] || [ "$$asset_url" = "None" ]; then \
			printf '[replay] Resolved release %s did not include a download URL\n' "$$replay_version" >&2; \
			exit 2; \
		fi; \
		replay_input="$$cache_root/replay/downloads/$$asset_name"; \
		if [ ! -f "$$replay_input" ]; then \
			printf '[replay] Downloading %s\n' "$$asset_name" >&2; \
			curl --fail --location --retry 5 --retry-delay 2 "$$asset_url" --output "$$replay_input"; \
		else \
			printf '[replay] Reusing downloaded release package: %s\n' "$$replay_input" >&2; \
		fi; \
	else \
		printf '[replay] REPLAY_DOWNLOAD=0 and REPLAY_INPUT is unset; rendered target will reuse cached replay inputs if present.\n' >&2; \
	fi; \
	if [ -n "$$replay_build_options" ]; then \
		replay_build_options="$$( $(PYTHON) -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).expanduser().resolve())' "$$replay_build_options" )"; \
	fi; \
	replay_key="$(FIRMWARE_BOARD)-$${replay_version:-manual}"; \
	printf '[replay] Running deterministic replay in %s with cache %s\n' "$$wt" "$$buildbox_root" >&2; \
	EDK2_CIX_BUILD_LOCK_ROOT="$$buildbox_root/locks" \
	scripts/with_repo_lock.sh $(MAKE) --no-print-directory __locked-replay \
		LOCKED_WORKTREE="$$wt" LOCKED_REPLAY_REPORT_ROOT="$$report_root" LOCKED_REPLAY_BUILDBOX="$$buildbox_root" LOCKED_REPLAY_TARGET="$@" \
		LOCKED_REPLAY_ROOT="$$buildbox_root/replay/$$replay_key" REPLAY_INPUT="$$replay_input" \
		REPLAY_BUILD_OPTIONS="$$replay_build_options" REPLAY_BUILD_DATE="$$replay_build_date"; \
	$(call check_bootloader1,outputs,deterministic-replay,upstream,) $(if $(strip $(REPLAY_BL1_REPORT)),--report "$(REPLAY_BL1_REPORT)"); \
	if [ "$@" = rolling-bookworm-replay ]; then exit 0; fi; \
	DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/build/mirror_build_outputs.py \
		--repo-root "$(CURDIR)" \
		--worktree "$$wt" \
		--dist-root "$(BUILD_DIST_ROOT)" \
		--release "$(REPLAY_SOURCE_TARGET)" \
		--build-target "deterministic-replay" \
		--board "$(FIRMWARE_BOARD)" \
		--firmware-target "$(FIRMWARE_TARGET)" \
		--artefact-mode "upstream" \
		--v "$(V)"

# The retained Makefile still prepares its own image for standalone use.
# The host has already prepared it, so skip only that prerequisite.
.PHONY: __locked-replay
__locked-replay:
	@set -eu; \
	scripts/with_repo_lock.sh --held; \
	buildbox_root="$(LOCKED_REPLAY_BUILDBOX)"; \
	report_root="$(LOCKED_REPLAY_REPORT_ROOT)"; \
	replay_root="$(LOCKED_REPLAY_ROOT)"; \
	distro="$(or $(strip $(FIRMWARE_DISTRO)),bookworm)"; \
	provenance=; \
	if [ "$(LOCKED_REPLAY_TARGET)" = rolling-bookworm-replay ]; then \
		mkdir -p "$$report_root"; \
		report_root="$$(mktemp -d "$$report_root/$(FIRMWARE_BOARD)-$(REPLAY_VERSION).XXXXXX")"; \
		provenance="$$report_root/environment.txt"; \
		{ printf 'build=%s\n' "$$(git rev-parse HEAD)"; \
		  printf 'source_tree=%s\n' "$$(git -C "$(LOCKED_WORKTREE)" rev-parse 'HEAD^{tree}')"; \
		  printf 'board=%s\nversion=%s\n' "$(FIRMWARE_BOARD)" "$(REPLAY_VERSION)"; \
		  if [ -f "$(REPLAY_INPUT)" ]; then shasum -a 256 "$(REPLAY_INPUT)"; fi; \
		} >"$$provenance"; \
		if image="$$(EDK2_CIX_BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" scripts/ci/ensure_replay_buildbox_image.sh --rolling-provenance "$$provenance")"; then :; else \
			result=$$?; printf 'image_preparation_exit=%s\n' "$$result" >>"$$provenance"; exit "$$result"; \
		fi; \
		iasl_release="$$(sed -n 's/^iasl_release=//p' "$$provenance")"; \
		if [ -e "$(LOCKED_WORKTREE)/build-cache/acpica/$$iasl_release" ]; then \
			printf '%s\n' '[replay] The rendered iASL cache can shadow the measured distro compiler.' >&2; \
			printf '%s\n' 'iasl_admission=cached-compiler' >>"$$provenance"; exit 2; \
		fi; \
		resolved_target="$(LOCKED_WORKTREE)/src/Build/$(FIRMWARE_BOARD)/$(FIRMWARE_TARGET)_GCC5"; \
		replay_root="$$report_root/replay"; \
		$(PYTHON) scripts/ci/record_rolling_replay_comparison.py before --report-dir "$$report_root" --rebuilt "$$resolved_target"; \
		export EDK2_CIX_IASL_RELEASE="$$iasl_release" EDK2_CIX_BUILDBOX_NAME=; \
		export EDK2_CIX_REPLAY_BUILDBOX_IMAGE="$$image" EDK2_CIX_REPLAY_BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" EDK2_CIX_REPLAY_DEP_PROFILE=firmware; \
		set -- -o prepare-replay-buildbox-image "DETERMINISTIC_REPLAY_IMAGE=$$image" DETERMINISTIC_REPLAY_DEP_PROFILE=firmware CCACHE_DISABLE=1; \
	elif [ "$$distro" = bookworm ]; then \
		image="$$(EDK2_CIX_VERBOSE="$(V)" EDK2_CIX_BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" scripts/ci/ensure_replay_buildbox_image.sh)"; \
		set -- -o prepare-replay-buildbox-image "DETERMINISTIC_REPLAY_IMAGE=$$image"; \
	else \
		set --; \
	fi; \
	result=0; \
	EDK2_CIX_BUILDBOX_NAME_FILE="$$buildbox_root/buildbox-name" \
	env -u EDK2_CIX_BUILD_LOCK_ROOT EDK2_CIX_REPO_LOCK_HELD=0 \
	$(MAKE) --no-print-directory -C "$(LOCKED_WORKTREE)" "$$@" deterministic-replay V="$(V)" \
		FIRMWARE_BOARD="$(FIRMWARE_BOARD)" \
		FIRMWARE_TARGET="$(FIRMWARE_TARGET)" \
		FIRMWARE_DISTRO="$$distro" \
		BUILDBOX_PLATFORM="$(BUILDBOX_PLATFORM)" \
		BUILDBOX_HOST_TMPDIR="$$buildbox_root/tmp" \
		CCACHE_DIR="/hosttmp/ccache" \
		CCACHE_WRAPPER_ROOT="/hosttmp/ccache-toolchain" \
		CIX_RELEASE_CACHE_ROOT="/hosttmp/cix-release" \
		FIPTOOL_DISTRO_STAMP="$$buildbox_root/fiptool/.buildbox-distro" \
		FIRMWARE_VALIDATION_REPORT_ROOT="$$report_root" \
		DETERMINISTIC_REPLAY_ROOT="$$replay_root" \
		DETERMINISTIC_REPLAY_MOUNT_ROOT="$$buildbox_root" \
		REPLAY_VERSION="$(REPLAY_VERSION)" \
		REPLAY_INPUT="$(REPLAY_INPUT)" \
		REPLAY_BUILD_OPTIONS="$(REPLAY_BUILD_OPTIONS)" \
		REPLAY_BUILD_DATE="$(REPLAY_BUILD_DATE)" || result=$$?; \
	if [ -n "$$provenance" ]; then \
		printf 'replay_exit=%s\n' "$$result" >>"$$provenance"; \
		$(PYTHON) scripts/ci/record_rolling_replay_comparison.py after --report-dir "$$report_root" --rebuilt "$$resolved_target" || \
			if [ "$$result" = 0 ]; then result=2; fi; \
	fi; \
	exit "$$result"

install:
	$(call run_release_make,buildbox-firmware-stage,install)

zip:
	$(call run_release_make,buildbox-zip)

targz:
	$(call run_release_make,buildbox-targz)

clean:
	$(call PROGRESS_PROBE,[clean] Removing stale filesystem cache entries)
	@DEBUG="$(DEBUG)" FORCE="$(FORCE)" V="$(V)" $(PYTHON) scripts/build/clean_cache.py --mode stale --force "$(FORCE)" --v "$(V)"

realclean:
	$(call PROGRESS_PROBE,[clean] Removing all filesystem cache entries)
	@DEBUG="$(DEBUG)" FORCE="$(FORCE)" V="$(V)" $(PYTHON) scripts/build/clean_cache.py --mode all --force "$(FORCE)" --v "$(V)"

prune:
	$(call PROGRESS_PROBE,[prune] Checking generated source/cache refs)
	@DEBUG="$(DEBUG)" DELETE="$(DELETE)" V="$(V)" $(PYTHON) scripts/integration/prune_cache_refs.py --delete "$(DELETE)" --v "$(V)"

create-minimised-clone:
	@if [ -z "$(DIR)" ]; then $(PYTHON) scripts/integration/create_minimised_clone.py --help; printf '%s\n' 'missing required variable: DIR' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[repo] Creating minimised clone in $(DIR))
	@DEBUG="$(DEBUG)" DIR="$(DIR)" REPACK="$(REPACK)" V="$(V)" $(PYTHON) scripts/integration/create_minimised_clone.py --dir "$(DIR)" --repack "$(REPACK)" --v "$(V)"

buildbox-firmware-build:
	$(call run_release_make,buildbox-firmware-build)

buildbox-firmware-stage:
	$(call run_release_make,buildbox-firmware-stage)

docs-build:
	$(call PROGRESS_PROBE,[docs] Starting documentation build)
	@DOCS_BUILD_MODE="$(DOCS_BUILD_MODE)" docs/scripts/run_docs_build.sh

docs-workflow-local:
	$(call PROGRESS_PROBE,[docs] Starting local documentation workflow)
	@docs/scripts/run_docs_workflow_local.sh

render-release-branch:
	@if [ -z "$(RELEASE)" ]; then $(MAKE) --no-print-directory render-release-branch-help; printf '%s\n' 'missing required variable: RELEASE' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[render] Resolving source target: $(RELEASE))
	@DEBUG="$(DEBUG)" RELEASE="$(RELEASE)" PERSIST="$(PERSIST)" REBUILD="$(REBUILD)" FORCE="$(FORCE)" V="$(V)" $(PYTHON) scripts/build/render_release_branch.py --require-release --persist "$(PERSIST)" --rebuild "$(REBUILD)" --force "$(FORCE)" --v "$(V)"

verify-release-branch:
	@if [ -z "$(RELEASE)" ]; then $(MAKE) --no-print-directory verify-release-branch-help; printf '%s\n' 'missing required variable: RELEASE' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[verify] Checking release branch: $(RELEASE))
	@DEBUG="$(DEBUG)" RELEASE="$(RELEASE)" WORKTREE="$(WORKTREE)" V="$(V)" $(PYTHON) scripts/integration/verify_release_branch.py --v "$(V)"

verify-build-matrix:
	$(call PROGRESS_PROBE,[verify] Checking build matrix)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/ci/verify_build_matrix.py --v "$(V)"

verify-manifest-integrity:
	$(call PROGRESS_PROBE,[verify] Checking manifest integrity)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/ci/verify_manifest_integrity.py --v "$(V)"

verify-source-policy:
	$(call PROGRESS_PROBE,[verify] Checking source policy)
	@DEBUG="$(DEBUG)" REF="$(REF)" V="$(V)" $(PYTHON) scripts/ci/verify_source_policy.py --ref "$(REF)" --v "$(V)"

verify-source-lifecycle:
	$(call PROGRESS_PROBE,[verify] Checking source lifecycle)
	@DEBUG="$(DEBUG)" FROM_REF="$(FROM_REF)" TARGET_REF="$(TARGET_REF)" SOURCE_LIFECYCLE_NORMALISE="$(SOURCE_LIFECYCLE_NORMALISE)" V="$(V)" $(PYTHON) scripts/ci/verify_source_lifecycle.py --from-ref "$(FROM_REF)" --target-ref "$(TARGET_REF)" --normalise-mode "$(SOURCE_LIFECYCLE_NORMALISE)" --v "$(V)"

check-ref-integrity:
	$(call PROGRESS_PROBE,[check] Checking ref integrity)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/ci/check_ref_integrity.py --v "$(V)"

verify-minimised-clone:
	$(call PROGRESS_PROBE,[verify] Checking minimised clone reconstruction)
	@DEBUG="$(DEBUG)" DIR="$(DIR)" KEEP="$(KEEP)" REPACK="$(REPACK)" V="$(V)" $(PYTHON) scripts/ci/verify_minimised_clone.py --dir "$(DIR)" --keep "$(KEEP)" --repack "$(REPACK)" --v "$(V)"

extract-vendor-delta:
	$(call PROGRESS_PROBE,[delta] Extracting vendor delta)
	@DEBUG="$(DEBUG)" VENDOR="$(VENDOR)" BASE_REF="$(BASE_REF)" VENDOR_REF="$(VENDOR_REF)" OUTPUT="$(OUTPUT)" PATCH_OUTPUT="$(PATCH_OUTPUT)" TARGET_REF="$(TARGET_REF)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/extract_vendor_delta.py --v "$(V)"

uplift-edk2-release: FORCE = 1
uplift-edk2-release:
	@if [ -z "$(EDK2_BASE)" ]; then $(MAKE) --no-print-directory uplift-edk2-release-help; printf '%s\n' 'missing required variable: EDK2_BASE' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[uplift] Starting EDK2 release uplift)
	@DEBUG="$(DEBUG)" EDK2_BASE="$(EDK2_BASE)" FROM_EDK2_BASE="$(FROM_EDK2_BASE)" RADXA_RELEASE="$(RADXA_RELEASE)" LINE="$(LINE)" CIX_RELEASE="$(CIX_RELEASE)" EDK2_REF="$(EDK2_REF)" EDK2_PLATFORMS_REF="$(EDK2_PLATFORMS_REF)" EDK2_NON_OSI_REF="$(EDK2_NON_OSI_REF)" COMPATIBILITY_REF="$(COMPATIBILITY_REF)" RADXA_REF="$(RADXA_REF)" UNOFFICIAL_REF="$(UNOFFICIAL_REF)" RESUME_RADXA_RELEASE="$(RESUME_RADXA_RELEASE)" UNOFFICIAL_REF_STAGE="$(or $(UNOFFICIAL_REF_STAGE),auto)" UPDATE_CURRENT="$(UPDATE_CURRENT)" UPDATE_POLICY="$(UPDATE_POLICY)" PROMOTE_EXISTING="$(PROMOTE_EXISTING)" FROM_REF="$(FROM_REF)" RELEASE="$(RELEASE)" SKIP_RENDER="$(SKIP_RENDER)" VERIFY="$(VERIFY)" WRITE="$(WRITE)" FORCE="$(FORCE)" ALLOW_REPLACE="$(ALLOW_REPLACE)" V="$(V)" $(PYTHON) scripts/integration/uplift_edk2_release.py --v "$(V)"

uplift-radxa-release:
	@if [ -z "$(FROM_RELEASE)" ] || [ -z "$(TO_RELEASE)" ]; then $(MAKE) --no-print-directory uplift-radxa-release-help; printf '%s\n' 'missing required variable(s): FROM_RELEASE TO_RELEASE' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[uplift] Starting Radxa release uplift)
	@DEBUG="$(DEBUG)" FROM_RELEASE="$(FROM_RELEASE)" TO_RELEASE="$(TO_RELEASE)" LINE="$(LINE)" EDK2_BASE="$(EDK2_BASE)" CIX_RELEASE="$(CIX_RELEASE)" FROM_UNOFFICIAL_REF="$(FROM_UNOFFICIAL_REF)" PORT_REF="$(PORT_REF)" UNOFFICIAL_REF="$(UNOFFICIAL_REF)" UNOFFICIAL_REF_STAGE="$(UNOFFICIAL_REF_STAGE)" MAKE_DEFAULT="$(MAKE_DEFAULT)" CHECKPOINT_ONLY="$(CHECKPOINT_ONLY)" SKIP_RENDER="$(SKIP_RENDER)" VERIFY="$(VERIFY)" WRITE="$(WRITE)" ALLOW_REPLACE="$(ALLOW_REPLACE)" V="$(V)" $(PYTHON) scripts/integration/uplift_radxa_release.py --v "$(V)"

select-unofficial-line:
	@if [ -z "$(LINE)" ]; then $(MAKE) --no-print-directory select-unofficial-line-help; printf '%s\n' 'missing required variable: LINE' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[select] Selecting unofficial default line)
	@DEBUG="$(DEBUG)" LINE="$(LINE)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/select_unofficial_line.py --v "$(V)"

integrate-source-release:
	$(call PROGRESS_PROBE,[integrate] Starting source integration)
	@DEBUG="$(DEBUG)" TYPE="$(TYPE)" COMPONENT="$(COMPONENT)" VENDOR="$(VENDOR)" RELEASE="$(RELEASE)" EDK2_BASE="$(EDK2_BASE)" FROM_EDK2_BASE="$(FROM_EDK2_BASE)" REF="$(REF)" RADXA_SOURCE="$(RADXA_SOURCE)" WRITE="$(WRITE)" ALLOW_REPLACE="$(ALLOW_REPLACE)" MATERIALISE="$(or $(MATERIALISE),1)" V="$(V)" $(PYTHON) scripts/integration/integrate_source_release.py --v "$(V)"

import-unofficial-commits:
	$(call PROGRESS_PROBE,[import-unofficial] Starting unofficial import)
	@if [ -n "$(PROPAGATE_CHECKPOINTS)" ]; then printf '%s\n' 'PROPAGATE_CHECKPOINTS was renamed to PROPAGATE_RELEASE_BRANCHES; use PROPAGATE_RELEASE_BRANCHES=all.' >&2; exit 2; fi
	@DEBUG="$(DEBUG)" FROM_REF="$(FROM_REF)" BASE_REF="$(BASE_REF)" SOURCE_UNOFFICIAL_REF="$(SOURCE_UNOFFICIAL_REF)" PROPAGATE_RELEASE_BRANCHES="$(PROPAGATE_RELEASE_BRANCHES)" UPDATE_RELEASE_TAGS="$(UPDATE_RELEASE_TAGS)" SOURCE_LIFECYCLE_NORMALISE="$(SOURCE_LIFECYCLE_NORMALISE)" ALLOW_SOURCE_REF_FROM="$(ALLOW_SOURCE_REF_FROM)" CONTINUE="$(CONTINUE)" ABORT="$(ABORT)" OP_ID="$(OP_ID)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/import_unofficial_commits.py --v "$(V)"

import-changes:
	$(if $(filter 1 true yes on,$(ABORT) $(ABORT_ALL)),,$(call PROGRESS_PROBE,[import-changes] Starting change import))
	@if [ -n "$(PROPAGATE_CHECKPOINTS)" ]; then printf '%s\n' 'PROPAGATE_CHECKPOINTS was renamed to PROPAGATE_RELEASE_BRANCHES; use PROPAGATE_RELEASE_BRANCHES=all.' >&2; exit 2; fi
	@DEBUG="$(DEBUG)" FROM_REF="$(FROM_REF)" BASE_REF="$(BASE_REF)" SOURCE_UNOFFICIAL_REF="$(SOURCE_UNOFFICIAL_REF)" PROPAGATE_RELEASE_BRANCHES="$(PROPAGATE_RELEASE_BRANCHES)" UPDATE_RELEASE_TAGS="$(UPDATE_RELEASE_TAGS)" COMMIT_MESSAGE="$(COMMIT_MESSAGE)" COMMIT_MESSAGE_FILE="$(COMMIT_MESSAGE_FILE)" SIGNOFF="$(SIGNOFF)" SOURCE_LIFECYCLE_NORMALISE="$(SOURCE_LIFECYCLE_NORMALISE)" CONTINUE="$(CONTINUE)" ABORT="$(ABORT)" ABORT_ALL="$(ABORT_ALL)" OP_ID="$(OP_ID)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/import_changes.py --v "$(V)"

inspect-import-conflicts:
	$(call PROGRESS_PROBE,[inspect] Inspecting import conflicts)
	@DEBUG="$(DEBUG)" OP_ID="$(OP_ID)" IMPORT_TOOL="$(IMPORT_TOOL)" SCRATCH="$(SCRATCH)" REPORT="$(REPORT)" V="$(V)" $(PYTHON) scripts/integration/inspect_import_conflicts.py

resolve-conflicts:
	$(call PROGRESS_PROBE,[resolve] Starting conflict resolver)
	@DEBUG="$(DEBUG)" OP_ID="$(OP_ID)" IMPORT_TOOL="$(IMPORT_TOOL)" SCRATCH="$(SCRATCH)" CONFLICT_PATHS="$(CONFLICT_PATHS)" CONFLICT_EDITOR="$(CONFLICT_EDITOR)" PRESERVE_SYMLINKS="$(PRESERVE_SYMLINKS)" ALLOW_CONFLICT_MARKERS="$(ALLOW_CONFLICT_MARKERS)" V="$(V)" $(PYTHON) scripts/integration/resolve_import_conflicts.py --v "$(V)"

propagate-release-branches:
	$(call PROGRESS_PROBE,[propagate] Propagating the selected Unofficial line tip to retained legacy EDK2 branches)
	@DEBUG="$(DEBUG)" FROM_REF="$(FROM_REF)" BASE_REF="$(BASE_REF)" SOURCE_UNOFFICIAL_REF="$(SOURCE_UNOFFICIAL_REF)" PROPAGATE_RELEASE_BRANCHES="all" UPDATE_RELEASE_TAGS="0" SOURCE_LIFECYCLE_NORMALISE="$(SOURCE_LIFECYCLE_NORMALISE)" ALLOW_SOURCE_REF_FROM="1" CONTINUE="$(CONTINUE)" ABORT="$(ABORT)" OP_ID="$(OP_ID)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/import_unofficial_commits.py --v "$(V)"

promote-unofficial-compatibility:
	@if [ -z "$(EDK2_BASE)" ] || [ -z "$(FROM_EDK2_BASE)" ]; then $(MAKE) --no-print-directory promote-unofficial-compatibility-help; printf '%s\n' 'missing required variable(s): EDK2_BASE FROM_EDK2_BASE' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[promote] Promoting retained EDK2 compatibility source to $(EDK2_BASE))
	@DEBUG="$(DEBUG)" EDK2_BASE="$(EDK2_BASE)" FROM_EDK2_BASE="$(FROM_EDK2_BASE)" FROM_REF="$(FROM_REF)" RESOLVED_REF="$(or $(RESOLVED_REF),$(REF))" ALLOW_REPLACE="$(ALLOW_REPLACE)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/promote_unofficial_compatibility.py --v "$(V)"

promote-unofficial-release:
	@if [ -z "$(EDK2_BASE)" ] || { [ -z "$(FROM_EDK2_BASE)" ] && [ "$(PROMOTE_EXISTING)" != 1 ]; }; then $(MAKE) --no-print-directory promote-unofficial-release-help; printf '%s\n' 'missing required variable(s): EDK2_BASE FROM_EDK2_BASE' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[promote] Promoting unofficial source to $(EDK2_BASE))
	@DEBUG="$(DEBUG)" EDK2_BASE="$(EDK2_BASE)" FROM_EDK2_BASE="$(FROM_EDK2_BASE)" RADXA_RELEASE="$(RADXA_RELEASE)" LINE="$(LINE)" CIX_RELEASE="$(CIX_RELEASE)" FROM_REF="$(FROM_REF)" RESOLVED_REF="$(or $(RESOLVED_REF),$(REF))" RESOLVED_REF_STAGE="$(RESOLVED_REF_STAGE)" UPDATE_CURRENT="$(or $(UPDATE_CURRENT),1)" UPDATE_POLICY="$(or $(UPDATE_POLICY),1)" PROMOTE_EXISTING="$(PROMOTE_EXISTING)" ALLOW_REPLACE="$(ALLOW_REPLACE)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/promote_unofficial_release.py --v "$(V)"

update-release-tags:
	$(call PROGRESS_PROBE,[tags] Checking unofficial release tags)
	@DEBUG="$(DEBUG)" TARGET_REF="$(TARGET_REF)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/integration/update_release_tags.py --v "$(V)"

check-identity-integrity:
	$(call PROGRESS_PROBE,[check] Checking identity integrity)
	@DEBUG="$(DEBUG)" SCAN_COMMITS="0" SCAN_SOURCE_REFS="0" V="$(V)" $(PYTHON) scripts/ci/check_identity_integrity.py --v "$(V)"

verify-identity-integrity:
	$(call PROGRESS_PROBE,[verify] Checking identity integrity)
	@DEBUG="$(DEBUG)" SCAN_COMMITS="1" SCAN_SOURCE_REFS="1" V="$(V)" $(PYTHON) scripts/ci/check_identity_integrity.py --v "$(V)"

check-vendor-workflow-drift:
	$(call PROGRESS_PROBE,[check] Checking vendor workflow drift)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/ci/check_vendor_workflow_drift.py --v "$(V)"

refresh-vendor-workflow-baseline:
	$(call PROGRESS_PROBE,[metadata] Refreshing reviewed vendor workflow baseline)
	@DEBUG="$(DEBUG)" REVIEWED="$(REVIEWED)" WRITE="$(WRITE)" V="$(V)" $(PYTHON) scripts/ci/check_vendor_workflow_drift.py --refresh 1 --reviewed "$(REVIEWED)" --write "$(WRITE)" --v "$(V)"

check-upstream-versions:
	$(call PROGRESS_PROBE,[check] Checking upstream versions)
	@DEBUG="$(DEBUG)" UPSTREAM_VERSION_MODE="$(UPSTREAM_VERSION_MODE)" UPSTREAM_VERSION_ONLY="$(UPSTREAM_VERSION_ONLY)" UPSTREAM_VERSION_FORMAT="$(UPSTREAM_VERSION_FORMAT)" UPSTREAM_VERSION_SNAPSHOT="$(UPSTREAM_VERSION_SNAPSHOT)" V="$(V)" $(PYTHON) scripts/ci/check_upstream_versions.py --v "$(V)"

publish-source-update:
	$(call PROGRESS_PROBE,[publish] Validating atomic build/source ref update)
	@DEBUG="$(DEBUG)" SOURCE_REFS="$(SOURCE_REFS)" REMOTE="$(REMOTE)" WRITE="$(WRITE)" FORCE="$(FORCE)" V="$(V)" $(PYTHON) scripts/integration/publish_source_update.py --v "$(V)"

check-source-metadata:
	$(call PROGRESS_PROBE,[check] Checking source metadata refresh state)
	@DEBUG="$(DEBUG)" CHECK="1" WRITE="0" RENDER_GENERATED="$(RENDER_GENERATED)" UPDATE_RELEASE_TAGS="$(UPDATE_RELEASE_TAGS)" V="$(V)" $(PYTHON) scripts/integration/refresh_source_metadata.py --check 1 --write 0 --render-generated "$(RENDER_GENERATED)" --update-release-tags "$(UPDATE_RELEASE_TAGS)" --v "$(V)"

check-remote-source-coherence:
	$(call PROGRESS_PROBE,[check] Comparing published source refs with build metadata)
	@DEBUG="$(DEBUG)" REMOTE="$(REMOTE)" $(PYTHON) scripts/ci/check_remote_source_coherence.py --remote "$(REMOTE)"

prepare-ci-source-refs:
	$(call PROGRESS_PROBE,[ci] Preparing exact runner-local source refs already present in the object database)
	@DEBUG="$(DEBUG)" WRITE="$(WRITE)" $(PYTHON) scripts/ci/check_remote_source_coherence.py --prepare-local --write "$(WRITE)"

refresh-source-metadata:
	$(call PROGRESS_PROBE,[metadata] Refreshing source metadata)
	@DEBUG="$(DEBUG)" WRITE="$(WRITE)" RENDER_GENERATED="$(RENDER_GENERATED)" UPDATE_RELEASE_TAGS="$(UPDATE_RELEASE_TAGS)" V="$(V)" $(PYTHON) scripts/integration/refresh_source_metadata.py --write "$(WRITE)" --render-generated "$(RENDER_GENERATED)" --update-release-tags "$(UPDATE_RELEASE_TAGS)" --v "$(V)"

check-help-cache:
	$(call PROGRESS_PROBE,[check] Checking help cache)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/build/help_cache.py --verify --v "$(V)"

check-first-output-latency:
	$(call PROGRESS_PROBE,[check] Checking first-output latency)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/ci/check_first_output_latency.py --v "$(V)"

refresh-help-cache:
	$(call PROGRESS_PROBE,[cache] Refreshing help cache)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/build/help_cache.py --refresh --v "$(V)"

ref-report:
	$(call PROGRESS_PROBE,[report] Generating ref report)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/integration/ref_report.py --v "$(V)"

cleanup-report:
	$(call PROGRESS_PROBE,[report] Generating cleanup report)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/integration/ref_report.py --cleanup --v "$(V)"

test:
	$(call PROGRESS_PROBE,[quality] Starting tests)
	@DEBUG="$(DEBUG)" V="$(V)" QUALITY_IMAGE="$(QUALITY_IMAGE)" scripts/ci/run_quality_container.sh test

test-firmware-emulator:
	$(call PROGRESS_PROBE,[emulator] Running the pinned Sky1 emulator self-tests)
	@$(PYTHON) scripts/ci/qualify_firmware_emulator.py --cache "$(FIRMWARE_CACHE_ROOT)/sky1emu"

qualify-firmware-emulator:
	$(call PROGRESS_PROBE,[emulator] Checking the selected existing SPI image)
	@$(PYTHON) scripts/ci/qualify_firmware_emulator.py --cache "$(FIRMWARE_CACHE_ROOT)/sky1emu" --image "$(EMULATOR_IMAGE)" --sha256 "$(EMULATOR_IMAGE_SHA256)" --profile "$(or $(EMULATOR_PROFILE),standard)"

build-stmm-component:
	$(call PROGRESS_PROBE,[stmm] Building the selected shared component)
	@test -n "$(STMM_COMPONENT_OUTPUT)" || { echo 'Set STMM_COMPONENT_OUTPUT to a new offline output directory' >&2; exit 2; }
	@$(PYTHON) scripts/ci/build_stmm_qualification.py --edk2 202611 \
		--services "$(or $(STMM_COMPONENT_SERVICES),vendor)" \
		--radxa-release "$(or $(STMM_COMPONENT_VENDOR_RELEASE),1.2.4)" \
		--image "$(or $(STMM_COMPONENT_IMAGE),edk2-cix-stmm-qualification)" \
		--output "$(STMM_COMPONENT_OUTPUT)"

test-local:
	$(call PROGRESS_PROBE,[quality] Starting local tests)
	@DEBUG="$(DEBUG)" V="$(V)" $(PYTHON) scripts/ci/quality_checks.py test

lint:
	$(call PROGRESS_PROBE,[quality] Starting lint checks)
	@DEBUG="$(DEBUG)" V="$(V)" QUALITY_IMAGE="$(QUALITY_IMAGE)" scripts/ci/run_quality_container.sh lint

gha-act-list:
	$(call PROGRESS_PROBE,[gha] Listing local GitHub Actions jobs)
	@ACT_WORKFLOW="$(ACT_WORKFLOW)" ACT_EVENT="$(ACT_EVENT)" ACT_JOB="$(ACT_JOB)" ACT_MATRIX="$(ACT_MATRIX)" ACT_SECRET_FILE="$(ACT_SECRET_FILE)" ACT_EXTRA_ARGS="$(ACT_EXTRA_ARGS)" ACT_CONCURRENT_JOBS="$(ACT_CONCURRENT_JOBS)" ACT_CONTAINER_ARCH="$(ACT_CONTAINER_ARCH)" ACT_RUNNER_IMAGE="$(ACT_RUNNER_IMAGE)" ACT_ALLOW_REMOTE_REF_DRIFT="$(ACT_ALLOW_REMOTE_REF_DRIFT)" scripts/ci/run_github_actions_with_act.sh list

gha-act-dry-run:
	@if [ -z "$(ACT_WORKFLOW)" ]; then printf '%s\n' 'missing required variable: ACT_WORKFLOW=.github/workflows/<file>.yaml' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[gha] Dry-running local GitHub Actions workflow: $(ACT_WORKFLOW))
	@ACT_WORKFLOW="$(ACT_WORKFLOW)" ACT_EVENT="$(ACT_EVENT)" ACT_JOB="$(ACT_JOB)" ACT_MATRIX="$(ACT_MATRIX)" ACT_SECRET_FILE="$(ACT_SECRET_FILE)" ACT_EXTRA_ARGS="$(ACT_EXTRA_ARGS)" ACT_CONCURRENT_JOBS="$(ACT_CONCURRENT_JOBS)" ACT_CONTAINER_ARCH="$(ACT_CONTAINER_ARCH)" ACT_RUNNER_IMAGE="$(ACT_RUNNER_IMAGE)" ACT_ALLOW_REMOTE_REF_DRIFT="$(ACT_ALLOW_REMOTE_REF_DRIFT)" scripts/ci/run_github_actions_with_act.sh dry-run

gha-act-run:
	@if [ -z "$(ACT_WORKFLOW)" ]; then printf '%s\n' 'missing required variable: ACT_WORKFLOW=.github/workflows/<file>.yaml' >&2; exit 2; fi
	$(call PROGRESS_PROBE,[gha] Running local GitHub Actions workflow: $(ACT_WORKFLOW))
	@ACT_WORKFLOW="$(ACT_WORKFLOW)" ACT_EVENT="$(ACT_EVENT)" ACT_JOB="$(ACT_JOB)" ACT_MATRIX="$(ACT_MATRIX)" ACT_SECRET_FILE="$(ACT_SECRET_FILE)" ACT_EXTRA_ARGS="$(ACT_EXTRA_ARGS)" ACT_CONCURRENT_JOBS="$(ACT_CONCURRENT_JOBS)" ACT_CONTAINER_ARCH="$(ACT_CONTAINER_ARCH)" ACT_RUNNER_IMAGE="$(ACT_RUNNER_IMAGE)" ACT_ALLOW_REMOTE_REF_DRIFT="$(ACT_ALLOW_REMOTE_REF_DRIFT)" scripts/ci/run_github_actions_with_act.sh run

render-release-branch-help:
	@$(PYTHON) scripts/build/render_release_branch.py --help

verify-release-branch-help:
	@$(PYTHON) scripts/integration/verify_release_branch.py --help

verify-build-matrix-help:
	@$(PYTHON) scripts/ci/verify_build_matrix.py --help

verify-source-policy-help:
	@$(PYTHON) scripts/ci/verify_source_policy.py --help

verify-source-lifecycle-help:
	@$(PYTHON) scripts/ci/verify_source_lifecycle.py --help

extract-vendor-delta-help:
	@$(PYTHON) scripts/integration/extract_vendor_delta.py --help

uplift-edk2-release-help:
	@$(PYTHON) scripts/integration/uplift_edk2_release.py --help

uplift-radxa-release-help:
	@$(PYTHON) scripts/integration/uplift_radxa_release.py --help

select-unofficial-line-help:
	@$(PYTHON) scripts/integration/select_unofficial_line.py --help

integrate-source-release-help:
	@$(PYTHON) scripts/integration/integrate_source_release.py --help

import-unofficial-commits-help:
	@$(PYTHON) scripts/integration/import_unofficial_commits.py --help

import-changes-help:
	@$(PYTHON) scripts/integration/import_changes.py --help

inspect-import-conflicts-help:
	@$(PYTHON) scripts/integration/inspect_import_conflicts.py --help

resolve-conflicts-help:
	@$(PYTHON) scripts/integration/resolve_import_conflicts.py --help

promote-unofficial-compatibility-help:
	@$(PYTHON) scripts/integration/promote_unofficial_compatibility.py --help

promote-unofficial-release-help:
	@$(PYTHON) scripts/integration/promote_unofficial_release.py --help

update-release-tags-help:
	@$(PYTHON) scripts/integration/update_release_tags.py --help

check-ref-integrity-help:
	@$(PYTHON) scripts/ci/check_ref_integrity.py --help

check-identity-integrity-help:
	@$(PYTHON) scripts/ci/check_identity_integrity.py --help

verify-identity-integrity-help:
	@$(PYTHON) scripts/ci/check_identity_integrity.py --help

check-vendor-workflow-drift-help:
	@$(PYTHON) scripts/ci/check_vendor_workflow_drift.py --help

check-upstream-versions-help:
	@$(PYTHON) scripts/ci/check_upstream_versions.py --help

publish-source-update-help:
	@$(PYTHON) scripts/integration/publish_source_update.py --help

check-remote-source-coherence-help:
	@$(PYTHON) scripts/ci/check_remote_source_coherence.py --help

check-source-metadata-help:
	@$(PYTHON) scripts/integration/refresh_source_metadata.py --help

refresh-source-metadata-help:
	@$(PYTHON) scripts/integration/refresh_source_metadata.py --help

create-minimised-clone-help:
	@$(PYTHON) scripts/integration/create_minimised_clone.py --help

verify-minimised-clone-help:
	@$(PYTHON) scripts/ci/verify_minimised_clone.py --help

prune-help:
	@$(PYTHON) scripts/integration/prune_cache_refs.py --help

refresh-help-cache-help:
	@$(PYTHON) scripts/build/help_cache.py --help

check-help-cache-help:
	@$(PYTHON) scripts/build/help_cache.py --help

check-first-output-latency-help:
	@$(PYTHON) scripts/ci/check_first_output_latency.py --help

ref-report-help:
	@$(PYTHON) scripts/integration/ref_report.py --help

cleanup-report-help:
	@$(PYTHON) scripts/integration/ref_report.py --help
