#!/usr/bin/env bash
# Mark a model (or its whole provider) unhealthy in the model-availability cache issue.
# Inputs via env: MODEL, REASON, PROVIDER (used only when REASON is balance or auth),
# CACHE_ISSUE, ISSUE_REPOSITORY, GITHUB_TOKEN.
set -Eeuo pipefail

cache_json=$(gh issue view "$CACHE_ISSUE" -R "$ISSUE_REPOSITORY" --json body --jq '.body' 2> /dev/null || echo '{}')
checked="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
if [[ "${REASON:-}" == balance || "${REASON:-}" == auth ]]; then
  new_cache=$(echo "$cache_json" | jq --arg provider "${PROVIDER:-}" --arg checked "$checked" \
    'with_entries(if (.key | split("/")[0]) == $provider then .value = {"ok": false, "checked": $checked} else . end)')
else
  new_cache=$(echo "$cache_json" | jq --arg model "$MODEL" --arg checked "$checked" \
    '. + {($model): {"ok": false, "checked": $checked}}')
fi
gh issue edit "$CACHE_ISSUE" -R "$ISSUE_REPOSITORY" --body "$new_cache" || true
