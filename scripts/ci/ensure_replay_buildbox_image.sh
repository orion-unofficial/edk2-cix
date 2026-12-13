#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd -- "$(dirname -- "$0")" && pwd -P)"
repo_root="$(dirname -- "$(dirname -- "$script_dir")")"
runtime_helper="${script_dir}/../default_container_runtimes.sh"
verbose="${EDK2_CIX_VERBOSE:-0}"

base_image="${EDK2_CIX_REPLAY_BASE_IMAGE:-debian:bookworm@sha256:1d6cd964917a13b547d1ea392dff9a000c3f36070686ebc5c8755d53fb374435}"
snapshot_timestamp="${EDK2_CIX_REPLAY_SNAPSHOT_TIMESTAMP:-20260406T235959Z}"
image_name="${EDK2_CIX_REPLAY_IMAGE_NAME:-}"
container_runtime="${EDK2_CIX_CONTAINER_RUNTIME:-}"
container_platform="${EDK2_CIX_BUILDBOX_PLATFORM:-}"
dockerfile_path="${repo_root}/containers/replay-bookworm/Dockerfile"
rolling_provenance=""

usage() {
    cat <<'EOF'
usage: scripts/ci/ensure_replay_buildbox_image.sh [--image <tag>] [--platform linux/amd64|linux/arm64]
       scripts/ci/ensure_replay_buildbox_image.sh --rolling-provenance <file> [--platform linux/amd64|linux/arm64]
EOF
}

while (( $# > 0 )); do
    case "$1" in
        --image)
            shift
            image_name="$1"
            ;;
        --platform)
            shift
            container_platform="$1"
            ;;
        --rolling-provenance)
            shift
            rolling_provenance="${1:?Missing rolling provenance path}"
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            printf '[replay-image] Unsupported argument: %s\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

normalize_arch() {
    case "$1" in
        amd64|x86_64)
            printf 'amd64\n'
            ;;
        arm64|aarch64)
            printf 'arm64\n'
            ;;
        *)
            printf '%s\n' "$1"
            ;;
    esac
}

if [[ -z "$container_platform" ]]; then
    case "$(normalize_arch "$(uname -m)")" in
        amd64)
            container_platform="linux/amd64"
            ;;
        arm64)
            container_platform="linux/arm64"
            ;;
        *)
            printf '[replay-image] Unsupported host architecture: %s\n' "$(uname -m)" >&2
            exit 2
            ;;
    esac
fi

case "$container_platform" in
    linux/amd64)
        replay_host_arch="amd64"
        manifest_path="${repo_root}/containers/replay-bookworm/packages.bookworm-amd64.txt"
        ;;
    linux/arm64)
        replay_host_arch="arm64"
        manifest_path="${repo_root}/containers/replay-bookworm/packages.bookworm-arm64.txt"
        ;;
    *)
        printf '[replay-image] Unsupported platform: %s\n' "$container_platform" >&2
        exit 2
        ;;
esac

image_name="${image_name:-edk2-cix-replay-bookworm:20260406-${replay_host_arch}}"

if [[ -z "$container_runtime" ]]; then
    while IFS= read -r candidate; do
        [[ -n "$candidate" ]] || continue
        if command -v "$candidate" >/dev/null 2>&1 && "$candidate" info >/dev/null 2>&1; then
            container_runtime="$candidate"
            break
        fi
    done < <(bash "$runtime_helper")
fi

if [[ -z "$container_runtime" ]]; then
    printf '[replay-image] No usable container runtime found.\n' >&2
    exit 1
fi

status() {
    printf '[replay-image] %s\n' "$*" >&2
}

if [[ -n "$rolling_provenance" ]]; then
    # Refer to the pulled base by digest so its tag cannot drift between pull and build.
    rolling_repository="mcr.microsoft.com/devcontainers/base"
    rolling_base="${rolling_repository}:bookworm"
    rolling_image="edk2-cix-replay-rolling-bookworm:${replay_host_arch}"
    "$container_runtime" pull --platform "$container_platform" "$rolling_base" >&2
    repo_digests="$("$container_runtime" image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$rolling_base")"
    matches=()
    while IFS= read -r digest; do
        if [[ "$digest" == "$rolling_repository"@sha256:* && "${digest##*@sha256:}" =~ ^[0-9a-f]{64}$ ]]; then
            matches+=("$digest")
        fi
    done <<< "$repo_digests"
    if (( ${#matches[@]} != 1 )); then
        status "Expected exactly one digest belonging to ${rolling_repository} on ${rolling_base}"
        exit 1
    fi
    resolved_base="${matches[0]}"
    iid_dir="$(mktemp -d)"
    trap 'rm -f -- "$iid_dir/image-id"; rmdir -- "$iid_dir"' EXIT
    "$container_runtime" build --no-cache --platform "$container_platform" --tag "$rolling_image" \
        --iidfile "$iid_dir/image-id" \
        --build-arg "BASE_IMAGE=${resolved_base}" --build-arg "REPLAY_HOST_ARCH=${replay_host_arch}" \
        --file "${dockerfile_path}.rolling" "${repo_root}/containers/replay-bookworm" >&2
    image_id="$(cat "$iid_dir/image-id")"
    if [[ ! "$image_id" =~ ^(sha256:)?[0-9a-f]{64}$ ]]; then
        status "Missing image ID for ${rolling_image}: ${image_id}"
        exit 1
    fi
    "$container_runtime" image inspect "$image_id" >/dev/null
    {
        printf 'platform=%s\nbase=%s\nimage_id=%s\n' "$container_platform" "$resolved_base" "$image_id"
        "$container_runtime" run --rm -i --platform "$container_platform" --entrypoint /bin/bash "$image_id" -les <<'TOOLS'
tool_prefix=""
if [ "$(dpkg --print-architecture)" = amd64 ]; then tool_prefix="aarch64-linux-gnu-"; fi
for tool in gcc ld "${tool_prefix}gcc" "${tool_prefix}ld" iasl openssl nasm; do
    path="$(command -v "$tool")"
    sha256sum "$path"
done
iasl_path="$(command -v iasl)"
iasl_banner="$("$iasl_path" -v)"
iasl_release="$(printf '%s\n' "$iasl_banner" | sed -n 's/.*version[[:space:]]\{1,\}\([0-9]\{8\}\).*/\1/p')"
printf 'iasl_path=%s\niasl_release=%s\n%s\n' "$iasl_path" "$iasl_release" "$iasl_banner"
gcc --version
"${tool_prefix}gcc" --version
"${tool_prefix}ld" --version
openssl version
nasm -v
dpkg-query -W
TOOLS
    } >>"$rolling_provenance"
    # The retained wrapper requires ACPICA 20200925 for compilation and the audit.
    # For that release its resolver has no downloader. Admit the distro binary
    # only when it satisfies that contract and can be selected from normal PATH.
    if [[ "$(sed -n 's/^iasl_release=//p' "$rolling_provenance")" != 20200925 ||
          "$(sed -n 's/^iasl_path=//p' "$rolling_provenance")" != /usr/bin/iasl ]]; then
        status "The retained replay recipe cannot use this distro iASL. Measured tool identity: ${rolling_provenance}"
        exit 2
    fi
    printf '%s\n' "$image_id"
    exit 0
fi

fingerprint="$(
    {
        printf 'base=%s\n' "$base_image"
        printf 'snapshot=%s\n' "$snapshot_timestamp"
        printf 'platform=%s\n' "$container_platform"
        printf 'arch=%s\n' "$replay_host_arch"
        shasum -a 256 <"$dockerfile_path"
        shasum -a 256 <"$manifest_path"
    } | shasum -a 256 | awk '{print $1}'
)"

label_key="edk2-cix.replay-image.fingerprint"
current_fingerprint="$("$container_runtime" image inspect "$image_name" --format "{{index .Config.Labels \"$label_key\"}}" 2>/dev/null || true)"

if [[ "$current_fingerprint" == "$fingerprint" ]]; then
    status "Pinned replay image already up to date: ${image_name} (${container_platform})"
    printf '%s\n' "$image_name"
    exit 0
fi

status "Building pinned replay image ${image_name} for ${container_platform}"

build_cmd=(
    "$container_runtime" build
    --platform "$container_platform"
    --tag "$image_name"
    --label "${label_key}=${fingerprint}"
    --build-arg "BASE_IMAGE=${base_image}"
    --build-arg "SNAPSHOT_TIMESTAMP=${snapshot_timestamp}"
    --build-arg "REPLAY_HOST_ARCH=${replay_host_arch}"
    --file "$dockerfile_path"
    "${repo_root}/containers/replay-bookworm"
)

if [[ "$verbose" == "1" ]]; then
    "${build_cmd[@]}" >&2
else
    "${build_cmd[@]}" >/dev/null
fi

status "Pinned replay image ready: ${image_name}"
printf '%s\n' "$image_name"
