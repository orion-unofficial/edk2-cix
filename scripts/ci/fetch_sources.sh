#!/usr/bin/env bash
# Run after actions/checkout in a disposable Actions workspace. Never
# truncate the history of a developer checkout or act's shared local clone.
set -euo pipefail

mode="${1:?expected tips, history or full}"
case "$mode" in tips|history|full) ;; *) exit 2 ;; esac
if [[ "${ACT:-}" == true ]]; then
    mode=history
elif [[ "${GITHUB_REF_NAME:-}" == qualification/orion-160-*/harness ]]; then
    # prepare-ci-source-refs needs candidate objects which may only be
    # reachable through staging heads, outside the published source refs.
    mode=full
fi

event=$(git rev-parse HEAD)
refs=('+refs/heads/source/*:refs/heads/source/*' '+refs/tags/source/*:refs/tags/source/*')
if [[ "$mode" == full ]]; then
    if [[ "$(git rev-parse --is-shallow-repository)" == false ]]; then
        # Full checkout already fetched all branches and tags. Materialise
        # local source names from that same snapshot without contacting origin.
        git fetch --atomic --quiet --no-tags --no-recurse-submodules . \
            '+refs/remotes/origin/source/*:refs/heads/source/*'
        git count-objects -vH
        exit 0
    fi
    refs+=('+refs/heads/*:refs/remotes/origin/*' '+refs/tags/*:refs/tags/*' "$event")
fi

# Keep the event checkout fixed even if a branch advanced in the meantime.
for attempt in 1 2 3; do
    depth=()
    if [[ "$mode" == tips ]]; then
        [[ "$(git rev-parse --is-shallow-repository)" == true ]] || {
            echo "Refusing to shorten a non-shallow checkout" >&2
            exit 2
        }
        depth=(--depth=1)
    elif [[ "$mode" == full && "$(git rev-parse --is-shallow-repository)" == true ]]; then
        depth=(--unshallow)
    fi
    echo "[checkout] $mode source fetch, attempt $attempt"
    if GIT_HTTP_LOW_SPEED_LIMIT=1024 GIT_HTTP_LOW_SPEED_TIME=60 \
        timeout --kill-after=15s 180s git fetch --atomic --no-tags --no-recurse-submodules \
        --quiet "${depth[@]}" origin "${refs[@]}"; then
        [[ "$(git rev-parse HEAD)" == "$event" ]]
        if [[ "$mode" == full ]]; then
            [[ "$(git rev-parse --is-shallow-repository)" == false ]]
        fi
        git count-objects -vH
        exit 0
    else
        status=$?
    fi
    if (( attempt == 3 )) || [[ "$status" != 124 && "$status" != 128 ]]; then
        exit "$status"
    fi
    sleep "$((5 * attempt + RANDOM % 6))"
done
