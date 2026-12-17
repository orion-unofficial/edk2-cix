#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd -- "$(dirname -- "$0")" && pwd -P)"
infra_root="$(dirname -- "$script_dir")"
repo_root="${EDK2_CIX_FIRMWARE_ROOT:?Set EDK2_CIX_FIRMWARE_ROOT to the rendered firmware workspace}"
repo_root="$(cd -- "$repo_root" && pwd -P)"
default_runtime_helper="${script_dir}/default_container_runtimes.sh"
host_os="${EDK2_CIX_HOST_OS:-$(uname -s 2>/dev/null || printf 'unknown\n')}"
workspace_parent="${EDK2_CIX_WORKSPACE_PARENT:-/workspaces}"
workspace_path="${EDK2_CIX_WORKSPACE_ROOT:-${workspace_parent}/$(basename -- "$repo_root")}"
host_workspace_root="$repo_root"
container_tmpdir="${EDK2_CIX_CONTAINER_TMPDIR:-/hosttmp}"
source_cache_root="${FIRMWARE_CACHE_ROOT:-${infra_root}/.cache/edk2-cix/firmware}/buildbox-source"
host_tmpdir="${EDK2_CIX_HOST_TMPDIR:-$source_cache_root}"
host_tmpdir="${host_tmpdir%/}"
if [[ -z "$host_tmpdir" ]]; then
    host_tmpdir="$source_cache_root"
fi
host_output_root="${EDK2_CIX_HOST_OUTPUT_ROOT:-}"
verbose="${EDK2_CIX_VERBOSE:-0}"
buildbox_name_prefix="edk2-cix-buildbox"
buildbox_name_file="${EDK2_CIX_BUILDBOX_NAME_FILE:-${host_tmpdir}/buildbox-name}"
container_image="${EDK2_CIX_BUILDBOX_IMAGE:-}"
container_runtime="${EDK2_CIX_CONTAINER_RUNTIME:-}"
container_platform="${EDK2_CIX_BUILDBOX_PLATFORM:-}"
dep_profile="${EDK2_CIX_DEP_PROFILE:-firmware}"
buildbox_image_label="edk2-cix.buildbox.image"
buildbox_platform_label="edk2-cix.buildbox.platform"
container_mount_args=()
expected_mounts=()
host_git_repo_usable=0

workspace_lock_root="${repo_root}/.buildbox/locks"
requested_lock_root="${EDK2_CIX_BUILD_LOCK_ROOT:-${host_tmpdir}/locks}"
export EDK2_CIX_BUILDBOX_LOCK_ROOT="${EDK2_CIX_BUILDBOX_LOCK_ROOT:-$requested_lock_root}"
# A legacy direct Make can start after this runner acquires a flock. An
# owner-file probe cannot make those two protocols mutually exclusive.
if ! cmp -s "${repo_root}/scripts/with_repo_lock.sh" "${script_dir}/with_repo_lock.sh" ||
   ! cmp -s "${repo_root}/scripts/repo_lock.py" "${script_dir}/repo_lock.py" ||
   ! cmp -s "${repo_root}/scripts/repo-lock.mk" "${script_dir}/repo-lock.mk" ||
   ! grep -Fq '/scripts/repo-lock.mk' "${repo_root}/src/Makefile" ||
   ! grep -Fq '/scripts/repo-lock.mk' "${repo_root}/.github/local/Makefile.local"; then
    printf '%s\n' '[buildbox] This workspace has no compatible lock protocol. Use a migrated checkpoint, or an isolated historical build with its own worktree and caches.' >&2
    exit 1
fi
if [[ "${1:-}" == "--check-workspace" && $# == 1 ]]; then
    exit 0
fi
mkdir -p "$workspace_lock_root" "$requested_lock_root" "$EDK2_CIX_BUILDBOX_LOCK_ROOT"
workspace_lock_root="$(cd -- "$workspace_lock_root" && pwd -P)"
requested_lock_root="$(cd -- "$requested_lock_root" && pwd -P)"
EDK2_CIX_BUILDBOX_LOCK_ROOT="$(cd -- "$EDK2_CIX_BUILDBOX_LOCK_ROOT" && pwd -P)"
lock_held() {
    EDK2_CIX_BUILD_LOCK_ROOT="$1" EDK2_CIX_BUILD_LOCK_NAME=repo-build \
        "${script_dir}/with_repo_lock.sh" --held
}
export EDK2_CIX_BUILD_LOCK_NAME=repo-build
if ! lock_held "$workspace_lock_root"; then
    # A caller already holding a cache lock must never wait in reverse order.
    if [[ "$EDK2_CIX_BUILDBOX_LOCK_ROOT" != "$workspace_lock_root" ]] &&
       lock_held "$EDK2_CIX_BUILDBOX_LOCK_ROOT"; then
        export EDK2_CIX_BUILD_LOCK_WAIT=0
    fi
    export EDK2_CIX_BUILD_LOCK_ROOT="$workspace_lock_root"
    exec "${script_dir}/with_repo_lock.sh" "${script_dir}/run_in_buildbox.sh" "$@"
fi
if [[ "$EDK2_CIX_BUILDBOX_LOCK_ROOT" != "$workspace_lock_root" ]] &&
   ! lock_held "$EDK2_CIX_BUILDBOX_LOCK_ROOT"; then
    export EDK2_CIX_BUILD_LOCK_ROOT="$EDK2_CIX_BUILDBOX_LOCK_ROOT"
    exec "${script_dir}/with_repo_lock.sh" "${script_dir}/run_in_buildbox.sh" "$@"
fi

random_hex_suffix() {
    LC_ALL=C od -An -N4 -tx1 /dev/urandom | tr -d ' \n'
}

resolve_container_name() {
    local stored_name name_dir

    if [[ -n "${EDK2_CIX_BUILDBOX_NAME:-}" ]]; then
        printf '%s\n' "${EDK2_CIX_BUILDBOX_NAME}"
        return 0
    fi

    if [[ -f "$buildbox_name_file" ]]; then
        IFS= read -r stored_name <"$buildbox_name_file" || true
        if [[ -n "$stored_name" ]]; then
            printf '%s\n' "$stored_name"
            return 0
        fi
    fi

    name_dir="$(dirname -- "$buildbox_name_file")"
    mkdir -p "$name_dir"
    stored_name="${buildbox_name_prefix}-$(random_hex_suffix)"
    printf '%s\n' "$stored_name" >"$buildbox_name_file"
    printf '%s\n' "$stored_name"
}

status() {
    printf '[buildbox] %s\n' "$*"
}

mirror_status_to_container_logs() {
    local message="$*"

    if [[ -z "${container_name:-}" ]]; then
        return 0
    fi
    if ! runtime container inspect "$container_name" >/dev/null 2>&1; then
        return 0
    fi
    if ! container_running; then
        return 0
    fi

    # shellcheck disable=SC2016
    runtime exec "$container_name" \
        bash -lc 'printf "%s\n" "$1" >>/proc/1/fd/1' \
        bash "[buildbox] ${message}" >/dev/null 2>&1 || true
}

describe_command() {
    local cmd="$1"
    shift || true

    case "$cmd" in
        make)
            local arg target=""
            for arg in "$@"; do
                case "$arg" in
                    -*|*=*)
                        continue
                        ;;
                    *)
                        target="$arg"
                        break
                        ;;
                esac
            done
            if [[ -n "$target" ]]; then
                printf 'make %s\n' "$target"
            else
                printf 'make\n'
            fi
            ;;
        bash|sh)
            printf '%s\n' "$cmd"
            ;;
        *)
            printf '%s\n' "$cmd"
            ;;
    esac
}

resolve_container_runtime() {
    if [[ -n "$container_runtime" ]]; then
        printf '%s\n' "$container_runtime"
        return 0
    fi

    local candidate
    local -a runtime_candidates=()
    local -a probe_failures=()

    while IFS= read -r candidate; do
        [[ -n "$candidate" ]] || continue
        runtime_candidates+=("$candidate")
    done < <(bash "$default_runtime_helper")

    if (( ${#runtime_candidates[@]} == 0 )); then
        runtime_candidates=(podman docker)
    fi

    for candidate in "${runtime_candidates[@]}"; do
        if ! command -v "$candidate" >/dev/null 2>&1; then
            continue
        fi
        if "$candidate" info >/dev/null 2>&1; then
            if [[ "$candidate" != "${runtime_candidates[0]}" ]] && command -v "${runtime_candidates[0]}" >/dev/null 2>&1; then
                status "Preferred runtime ${runtime_candidates[0]} was not usable; falling back to ${candidate}" >&2
            fi
            printf '%s\n' "$candidate"
            return 0
        fi
        probe_failures+=("$candidate")
    done

    if (( ${#probe_failures[@]} > 0 )); then
        cat >&2 <<EOF
[buildbox] Tried the available container runtimes in this order: ${runtime_candidates[*]}
[buildbox] None of the installed runtimes responded successfully to 'info': ${probe_failures[*]}
[buildbox] Start the preferred runtime or set EDK2_CIX_CONTAINER_RUNTIME explicitly if you want to force one.
EOF
        exit 1
    fi

    cat >&2 <<'EOF'
[buildbox] Neither podman nor docker is available on PATH.
EOF
    exit 1
}

runtime() {
    "$container_runtime" "$@"
}

record_bind_mount() {
    local source="$1"
    local target="$2"
    local options="${3:-}"
    local mount_spec existing writable=true

    if [[ ! -e "$source" ]]; then
        return 0
    fi

    if [[ "$source" != /* || "$target" != /* || "$source$target" == *:* || "$source$target" == *$'\n'* || "$target" == *=* ]]; then
        printf '[buildbox] Unsafe bind mount path: %q -> %q\n' "$source" "$target" >&2
        exit 2
    fi
    if [[ "$options" == ro ]]; then
        writable=false
    fi
    mount_spec="${target}=${source}=${writable}"
    for existing in "${expected_mounts[@]:-}"; do
        if [[ "$existing" == "$mount_spec" ]]; then
            return 0
        fi
        if [[ "$existing" == "${target}="* ]]; then
            printf '[buildbox] Conflicting bind mounts for %q\n' "$target" >&2
            exit 2
        fi
    done

    expected_mounts+=("$mount_spec")
    if [[ -n "$options" ]]; then
        container_mount_args+=(-v "${source}:${target}:${options}")
    else
        container_mount_args+=(-v "${source}:${target}")
    fi
}

resolve_git_common_dir() {
    local common_dir

    common_dir="$(git -C "$repo_root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
    if [[ -n "$common_dir" ]]; then
        printf '%s\n' "$common_dir"
        return 0
    fi

    common_dir="$(git -C "$repo_root" rev-parse --git-common-dir 2>/dev/null || true)"
    if [[ -z "$common_dir" ]]; then
        return 1
    fi
    if [[ "$common_dir" == /* ]]; then
        printf '%s\n' "$common_dir"
        return 0
    fi

    (
        cd "$repo_root"
        cd "$common_dir" 2>/dev/null && pwd -P
    )
}

prepare_container_mounts() {
    local workspace_root_real git_common_dir_real git_objects git_path git_path_real alternate
    local -a extra_git_paths=()

    container_mount_args=()
    expected_mounts=()
    host_git_repo_usable=0
    record_bind_mount "$host_workspace_root" "$workspace_path"
    record_bind_mount "$infra_root" /build-infra ro
    record_bind_mount "$host_output_root" /hostcache
    record_bind_mount "$host_tmpdir" "$container_tmpdir"

    if ! git -C "$repo_root" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        return 0
    fi
    host_git_repo_usable=1

    workspace_root_real="$(cd "$host_workspace_root" && pwd -P)"
    git_common_dir_real="$(resolve_git_common_dir 2>/dev/null || true)"
    if [[ -n "$git_common_dir_real" && -d "$git_common_dir_real" ]]; then
        git_common_dir_real="$(cd "$git_common_dir_real" && pwd -P)"
    else
        git_common_dir_real=""
    fi

    while IFS= read -r git_path; do
        [[ -n "$git_path" ]] || continue
        [[ -d "$git_path" ]] || continue
        git_path_real="$(cd "$git_path" && pwd -P)"
        case "${git_path_real}/" in
            "${workspace_root_real}/"*)
                continue
                ;;
        esac
        if [[ -n "$git_common_dir_real" && "$git_path_real" != "$git_common_dir_real" ]]; then
            case "${git_path_real}/" in
                "${git_common_dir_real}/"*)
                    continue
                    ;;
            esac
        fi
        extra_git_paths+=("$git_path")
    done < <(
        git -C "$repo_root" rev-parse --absolute-git-dir 2>/dev/null || true
        resolve_git_common_dir 2>/dev/null || true
    )

    git_objects="$(git -C "$repo_root" rev-parse --path-format=absolute --git-path objects 2>/dev/null || true)"
    if [[ -f "${git_objects}/info/alternates" ]]; then
        while IFS= read -r alternate; do
            [[ -n "$alternate" ]] || continue
            if [[ "$alternate" != /* ]]; then
                alternate="${git_objects}/${alternate}"
            fi
            [[ -d "$alternate" ]] || continue
            alternate="$(cd -- "$alternate" && pwd -P)"
            case "${alternate}/" in
                "${workspace_root_real}/"*)
                    continue
                    ;;
            esac
            if [[ -n "$git_common_dir_real" ]]; then
                case "${alternate}/" in
                    "${git_common_dir_real}/"*)
                        continue
                        ;;
                esac
            fi
            extra_git_paths+=("$alternate")
        done <"${git_objects}/info/alternates"
    fi

    if (( ${#extra_git_paths[@]} > 0 )); then
        status "Exposing external git metadata and objects inside the buildbox so source metadata can resolve"
    fi

    for git_path in "${extra_git_paths[@]}"; do
        record_bind_mount "$git_path" "$git_path" ro
    done
}

normalize_arch() {
    case "$1" in
        x86_64|amd64)
            printf 'amd64\n'
            ;;
        aarch64|arm64)
            printf 'arm64\n'
            ;;
        *)
            printf '%s\n' "$1"
            ;;
    esac
}

default_container_platform() {
    case "$(normalize_arch "$(uname -m)")" in
        amd64)
            printf 'linux/amd64\n'
            ;;
        arm64)
            printf 'linux/arm64\n'
            ;;
        *)
            cat >&2 <<EOF
[buildbox] Unsupported host architecture: $(uname -m)
[buildbox] Set EDK2_CIX_BUILDBOX_PLATFORM explicitly if your runtime supports a different target platform.
EOF
            exit 1
            ;;
    esac
}

default_container_image() {
    printf 'mcr.microsoft.com/devcontainers/base:bookworm\n'
}

container_status() {
    runtime inspect -f '{{.State.Status}}' "$container_name" 2>/dev/null || printf 'missing\n'
}

container_running() {
    [[ "$(runtime inspect -f '{{.State.Running}}' "$container_name" 2>/dev/null || printf 'false\n')" == "true" ]]
}

container_label() {
    local label_key="$1"
    runtime inspect -f "{{index .Config.Labels \"$label_key\"}}" "$container_name" 2>/dev/null || true
}

report_container_start_failure() {
    local current_status exit_code runtime_error recent_logs host_arch
    current_status="$(container_status)"
    exit_code="$(runtime inspect -f '{{.State.ExitCode}}' "$container_name" 2>/dev/null || printf 'unknown\n')"
    runtime_error="$(runtime inspect -f '{{.State.Error}}' "$container_name" 2>/dev/null || true)"
    recent_logs="$(runtime logs --tail 20 "$container_name" 2>&1 || true)"
    host_arch="$(normalize_arch "$(uname -m)")"

    cat >&2 <<EOF
[buildbox] Container ${container_name} failed to stay running.
[buildbox] image: ${container_image}
[buildbox] platform: ${container_platform}
[buildbox] state: ${current_status}
[buildbox] exit code: ${exit_code}
EOF

    if [[ -n "$runtime_error" && "$runtime_error" != "<no value>" ]]; then
        printf '[buildbox] runtime error: %s\n' "$runtime_error" >&2
    fi

    if [[ -n "${recent_logs//[$'\t\r\n ']}" ]]; then
        printf '[buildbox] recent container logs:\n%s\n' "$recent_logs" >&2
    fi

    if [[ "$container_platform" == "linux/amd64" && "$host_arch" == "arm64" ]]; then
        cat >&2 <<'EOF'
[buildbox] This usually means the host cannot execute amd64 containers yet.
[buildbox] Leave EDK2_CIX_BUILDBOX_PLATFORM unset for the native arm64/Trixie buildbox path.
[buildbox] For exact upstream replay on arm64 hosts, keep EDK2_CIX_BUILDBOX_PLATFORM=linux/amd64 and ensure x86_64 emulation/binfmt support is configured for podman or docker.
EOF
    fi

    exit 1
}

wait_for_container_running() {
    local current_status
    for _attempt in {1..20}; do
        current_status="$(container_status)"
        case "$current_status" in
            running)
                return 0
                ;;
            created|configured|starting)
                sleep 0.25
                ;;
            *)
                break
                ;;
        esac
    done

    if container_running; then
        return 0
    fi

    report_container_start_failure
}

verify_workspace() {
    if ! runtime exec -w "$workspace_path" "$container_name" test -f Makefile; then
        cat >&2 <<EOF
[buildbox] Expected the repo root to be mounted at ${workspace_path}, but Makefile is missing there.
[buildbox] Check EDK2_CIX_WORKSPACE_ROOT/EDK2_CIX_WORKSPACE_PARENT, the host workspace bind mount, and the checkout path.
EOF
        exit 1
    fi

    if ! runtime exec -w "$workspace_path" "$container_name" test -f src/Makefile; then
        cat >&2 <<EOF
[buildbox] Expected src/Makefile inside ${workspace_path}, but it was not found.
[buildbox] This usually means the wrong host directory was mounted into the build container.
EOF
        exit 1
    fi
}

container_git_repo_usable() {
    runtime exec -w "$workspace_path" "$container_name" \
        git -C "$workspace_path" rev-parse --is-inside-work-tree >/dev/null 2>&1
}

ensure_git_safe_directory() {
    local git_error

    if [[ "$host_git_repo_usable" != "1" ]]; then
        return 0
    fi

    if container_git_repo_usable; then
        return 0
    fi

    status "Marking ${workspace_path} as a safe Git directory inside ${container_name}"
    if ! runtime exec -w "$workspace_path" "$container_name" \
        git config --global --add safe.directory "$workspace_path" >/dev/null 2>&1; then
        git_error="$(runtime exec -w "$workspace_path" "$container_name" \
            git config --global --add safe.directory "$workspace_path" 2>&1 || true)"
        cat >&2 <<EOF
[buildbox] Failed to mark ${workspace_path} as a safe Git directory inside ${container_name}.
${git_error}
EOF
        exit 1
    fi

    if container_git_repo_usable; then
        return 0
    fi

    git_error="$(runtime exec -w "$workspace_path" "$container_name" \
        git -C "$workspace_path" rev-parse --is-inside-work-tree 2>&1 || true)"
    cat >&2 <<EOF
[buildbox] Git still cannot access the mounted repo at ${workspace_path} inside ${container_name}.
[buildbox] This prevents build metadata from resolving correctly.
${git_error}
EOF
    exit 1
}

runtime_exec_command() {
    local mirror_logs="$1"
    shift

    local -a exec_args=()
    local -a command_args=()
    local setup_script=""

    while (( $# > 0 )); do
        if [[ "$1" == "--" ]]; then
            shift
            break
        fi
        exec_args+=("$1")
        shift
    done

    command_args=("$@")
    if (( ${#command_args[@]} == 0 )); then
        cat >&2 <<'EOF'
[buildbox] runtime_exec_command requires a command after --.
EOF
        exit 2
    fi
    case "${command_args[0]##*/}" in
        make|gmake)
            command_args=(/usr/bin/make "${command_args[@]:1}" "MAKE=/build-infra/scripts/make_in_buildbox.py")
            ;;
    esac
    if [[ "$mirror_logs" == "build" ]]; then
        # The host keeps both outer locks. Docker exec cannot inherit host
        # descriptors, so take a separate lock for container Make recursion.
        command_args=(env EDK2_CIX_BUILD_LOCK_ROOT="$workspace_path/.buildbox/locks"
                      EDK2_CIX_BUILD_LOCK_NAME=repo-build-delegated
                      /build-infra/scripts/with_repo_lock.sh "${command_args[@]}")
        if [[ "$dep_profile" != "replay" ]] &&
           grep -Eq '^[[:blank:]]*if command -v iasl >/dev/null 2>&1; then' "${repo_root}/src/Makefile" &&
           ! grep -Eq '^[[:blank:]]*IASL_RESOLVER[[:blank:]]*[:+?!=]*=' "${repo_root}/src/Makefile"; then
            # These recipes derive IASL_PREFIX from bare iasl in PATH.
            # Select the verified dependency-bootstrap compiler in this exec.
            exec_args+=(-e "EDK2_CIX_ACPICA_CACHE_ROOT=${container_tmpdir}/acpica")
            # shellcheck disable=SC2016
            setup_script='
iasl_path="$(/build-infra/scripts/ensure_iasl.sh --print-path)"
export PATH="${iasl_path%/*}:$PATH"
if [[ "$(command -v iasl)" != "$iasl_path" ]]; then
    printf "[buildbox] Cannot expose the verified ACPICA compiler as iasl: %s\n" "$iasl_path" >&2
    exit 1
fi
'
        fi
        # The host creates this private directory, but rootful containers
        # create the nested export directories. Return just those directories
        # to the invoking owner before the host EXIT trap, even on errors.
        if [[ -n "${ORION_STAGE_DIR:-}" ]]; then
            local leaf="${ORION_STAGE_DIR##*/}"
            if [[ ! "$leaf" =~ ^[.]orion-[[:alnum:]]{8}$ ||
                  ! "$ORION_STAGE_DIR" -ef "$repo_root/dist/$leaf" || -L "$ORION_STAGE_DIR" ]]; then
                printf '%s\n' '[buildbox] Invalid private staging directory' >&2
                return 2
            fi
            exec_args+=(-e "ORION_STAGE_DIR=$workspace_path/dist/$leaf")
            # shellcheck disable=SC2016
            setup_script+='
restore_stage_owner() {
    local owner
    [[ -d "$ORION_STAGE_DIR" && ! -L "$ORION_STAGE_DIR" ]] || return 1
    owner="$(stat -c %u -- "$ORION_STAGE_DIR")"
    find "$ORION_STAGE_DIR" -xdev -mindepth 1 -type d ! -uid "$owner" -exec chown -h "$owner" -- {} +
}
trap restore_stage_owner EXIT
'
        fi
        mirror_logs=1
    fi

    if [[ "$mirror_logs" != "1" ]]; then
        runtime exec "${exec_args[@]}" "$container_name" "${command_args[@]}"
        return 0
    fi

    # shellcheck disable=SC2016
    runtime exec "${exec_args[@]}" "$container_name" \
        bash -lc '
set -euo pipefail
'"$setup_script"'mirror_stdout=/proc/1/fd/1
mirror_stderr=/proc/1/fd/2

if [[ -w "$mirror_stdout" && -w "$mirror_stderr" ]]; then
    "$@" \
        > >(tee "$mirror_stdout") \
        2> >(tee "$mirror_stderr" >&2)
else
    "$@"
fi
' bash "${command_args[@]}"
}

ensure_container() {
    if runtime container inspect "$container_name" >/dev/null 2>&1; then
        local mounts existing_image existing_platform expected_mount
        mounts="$(runtime inspect -f '{{range .Mounts}}{{printf "%s=%s=%t\n" .Destination .Source .RW}}{{end}}' "$container_name")"
        existing_image="$(container_label "$buildbox_image_label")"
        existing_platform="$(container_label "$buildbox_platform_label")"
        for expected_mount in "${expected_mounts[@]}"; do
            if ! grep -Fxq "$expected_mount" <<<"$mounts"; then
                status "Recreating ${container_name} with the expected workspace mounts and buildbox settings"
                runtime rm -f "$container_name" >/dev/null
                break
            fi
        done
        if ! runtime container inspect "$container_name" >/dev/null 2>&1; then
            :
        elif [[ "$existing_image" != "$container_image" ]] || \
            [[ "$existing_platform" != "$container_platform" ]]; then
            status "Recreating ${container_name} with the expected workspace mounts and buildbox settings"
            runtime rm -f "$container_name" >/dev/null
        elif ! container_running; then
            status "Starting existing container ${container_name}"
            if ! runtime start "$container_name" >/dev/null; then
                report_container_start_failure
            fi
            wait_for_container_running
            return 0
        else
            return 0
        fi
    fi

    status "Creating container ${container_name}"
    # shellcheck disable=SC2016
    runtime run -d \
        --name "$container_name" \
        --label "${buildbox_image_label}=${container_image}" \
        --label "${buildbox_platform_label}=${container_platform}" \
        --platform "$container_platform" \
        --ulimit nofile=1024:524288 \
        "${container_mount_args[@]}" \
        -w "$workspace_path" \
        "$container_image" \
        sleep infinity >/dev/null
    wait_for_container_running
}

while (( $# > 0 )); do
    case "$1" in
        --dep-profile)
            shift
            if (( $# == 0 )); then
                cat >&2 <<'EOF'
usage: scripts/run_in_buildbox.sh [--dep-profile firmware|packaging|replay] <command> [args...]
EOF
                exit 2
            fi
            dep_profile="$1"
            shift
            ;;
        --)
            shift
            break
            ;;
        *)
            break
            ;;
    esac
done

case "$dep_profile" in
    firmware|packaging|replay)
        ;;
    *)
        cat >&2 <<EOF
[buildbox] Unsupported dependency profile: ${dep_profile}
EOF
        exit 2
        ;;
esac

if (( $# == 0 )); then
    cat >&2 <<'EOF'
usage: scripts/run_in_buildbox.sh [--dep-profile firmware|packaging|replay] <command> [args...]
EOF
    exit 2
fi

# A single identity covers dependency bootstrap and every nested build. Pass
# the verified archive through the existing buildbox cache, never the API token.
acpica_env=(-e ORION_LEGACY_ACPICA=1)
if [[ "$dep_profile" != replay && -f "$repo_root/scripts/acpica.py" && " $* " != *" ARTEFACT_MODE=upstream "* ]]; then
    acpica_pin="$(python3 "$script_dir/acpica.py" --prepare "$host_tmpdir/acpica")"
    acpica_env=(-e "ACPICA_IDENTITY=$acpica_pin")
    export ACPICA_IDENTITY="$acpica_pin"
    # Nested host makes may run from a different working directory.
    unset ACPICA_ARCHIVE
    status "ACPICA $acpica_pin"
fi

# Retain release-specific variant choices, including mixed Bookworm/Trixie
# matrices, while this checkout owns each container invocation.
case "${1##*/}" in
    make|gmake)
        for buildbox_arg in "${@:2}"; do
            case "$buildbox_arg" in
                build-all|build-all-zip|build-all-targz)
                    export EDK2_CIX_HOST_VARIANTS=1 EDK2_CIX_BUILD_INFRA_ROOT="$infra_root"
                    export EDK2_CIX_VARIANT_WORKSPACE="$workspace_path"
                    EDK2_CIX_HOST_MAKE="$(command -v "$1")"
                    export EDK2_CIX_HOST_MAKE
                    unset EDK2_CIX_IN_BUILDBOX
                    mkdir -p "${repo_root}/.buildbox/tmp"
                    cd -- "$repo_root"
                    exec "$@" "MAKE=${script_dir}/make_in_buildbox.py"
                    ;;
            esac
        done
        ;;
esac

mkdir -p "$host_tmpdir"
host_tmpdir="$(cd "$host_tmpdir" && pwd -P)"
host_output_root="${host_output_root:-$host_tmpdir}"
mkdir -p "$host_output_root"
host_output_root="$(cd "$host_output_root" && pwd -P)"
prepare_container_mounts
container_runtime="$(resolve_container_runtime)"
container_name="$(resolve_container_name)"
container_platform="${container_platform:-$(default_container_platform)}"
container_image="${container_image:-$(default_container_image "$container_platform")}"
status "Using container runtime: ${container_runtime}"
status "Using container platform: ${container_platform}"
status "Using buildbox cache: ${host_tmpdir}"
status "Using container image: ${container_image}"
if ! runtime image inspect "$container_image" >/dev/null 2>&1; then
    status "Pulling missing container image ${container_image} for ${container_platform}"
    runtime pull --platform "$container_platform" "$container_image"
fi

ensure_container
verify_workspace

status "Ensuring ${dep_profile} build dependencies are present"
mirror_status_to_container_logs "Ensuring ${dep_profile} build dependencies are present"
runtime_exec_command 1 \
    "${acpica_env[@]}" \
    -e "EDK2_CIX_VERBOSE=${verbose}" \
    -e "EDK2_CIX_ACPICA_CACHE_ROOT=${container_tmpdir}/acpica" \
    -e "EDK2_CIX_SOURCE_SFH=${EDK2_CIX_SOURCE_SFH:-0}" \
    -w "$workspace_path" \
    -- \
    bash /build-infra/scripts/ensure_build_deps.sh --profile "$dep_profile"
ensure_git_safe_directory

if [[ -n "${EDK2_CIX_FIRMWARE_DISTRO:-}" ]]; then
    python3 "${script_dir}/buildbox_fiptool_state.py" --prepare \
        --build-dir "${repo_root}/src/tools/arm-trusted-firmware-fiptool/build" \
        --stamp-path "${host_tmpdir}/fiptool/.buildbox-distro" \
        --requested-distro "$EDK2_CIX_FIRMWARE_DISTRO"
fi

if [[ "$verbose" == "1" ]]; then
    status "Running in ${container_name}: $*"
    mirror_status_to_container_logs "Running in ${container_name}: $*"
else
    status "Running $(describe_command "$@") in ${container_name}"
    mirror_status_to_container_logs "Running $(describe_command "$@") in ${container_name}"
fi
runtime_exec_command build \
    "${acpica_env[@]}" \
    -e "EDK2_CIX_ACPICA_CACHE_ROOT=${container_tmpdir}/acpica" \
    -e "EDK2_CIX_HOST_OS=${host_os}" \
    -e EDK2_CIX_IN_BUILDBOX=1 \
    -e "EDK2_CIX_VERBOSE=${verbose}" \
    -w "$workspace_path" \
    -- \
    "$@"

if [[ -n "${EDK2_CIX_FIRMWARE_DISTRO:-}" ]]; then
    mkdir -p "${host_tmpdir}/fiptool"
    printf '%s\n' "$EDK2_CIX_FIRMWARE_DISTRO" >"${host_tmpdir}/fiptool/.buildbox-distro"
fi
