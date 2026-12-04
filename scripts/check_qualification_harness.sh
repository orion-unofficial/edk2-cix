#!/usr/bin/env bash

set -euo pipefail

event_sha="${GITHUB_SHA:-}"
ref_name="${GITHUB_REF_NAME:-}"
if [[ ! "$event_sha" =~ ^[0-9a-f]{40}$ ||
      "${WORKFLOW_SHA:-}" != "$event_sha" ||
      "$(git rev-parse HEAD)" != "$event_sha" ]]; then
    printf '%s\n' '[qualification] Workflow, event and checkout SHAs must agree.' >&2
    exit 2
fi
if [[ "$ref_name" == qualification/orion-160-* &&
      "$ref_name" != "qualification/orion-160-${event_sha}/harness" ]]; then
    printf '%s\n' '[qualification] The staging branch must name the exact event SHA.' >&2
    exit 2
fi
