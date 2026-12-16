#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${1:-}" == --validate-deny-list ]]; then
  deny_file="${2:?deny-list file is required}"
  if [[ ! -r "$deny_file" || ! -f "$deny_file" ]]; then
    printf '%s\n' 'model deny-list is invalid or unreadable' >&2
    exit 2
  fi
  if grep -Eq '^[[:space:]]*$' "$deny_file"; then
    printf '%s\n' 'model deny-list is invalid or unreadable' >&2
    exit 2
  fi
  deny_status=0
  grep -Eq -f "$deny_file" < /dev/null || deny_status=$?
  if ((deny_status > 1)); then
    printf '%s\n' 'model deny-list is invalid or unreadable' >&2
    exit 2
  fi
  exit 0
fi

available_file="${1:?available-models file is required}"
deny_file="${2:-$(dirname "$0")/model-deny-list.txt}"

if [[ ! -r "$available_file" || ! -r "$deny_file" || ! -f "$deny_file" ]]; then
  printf '%s\n' 'model selection input is missing' >&2
  exit 2
fi

if grep -Eq '^[[:space:]]*$' "$deny_file"; then
  printf '%s\n' 'model deny-list is invalid or unreadable' >&2
  exit 2
fi

deny_status=0
grep -Eq -f "$deny_file" < /dev/null || deny_status=$?
if ((deny_status > 1)); then
  printf '%s\n' 'model deny-list is invalid or unreadable' >&2
  exit 2
fi

is_allowed() {
  local model="$1"
  local deny_status=0
  grep -Eq -f "$deny_file" <<< "$model" || deny_status=$?
  if ((deny_status > 1)); then
    printf '%s\n' 'model deny-list is invalid or unreadable' >&2
    return 2
  fi
  ((deny_status == 1))
}

has_openai_oauth() {
  local auth_file="${OPENCODE_AUTH_FILE:-$HOME/.local/share/opencode/auth.json}"
  [[ -s "$auth_file" ]] && jq -e '(.openai.type == "oauth") and (.openai.access | type == "string" and length > 0) and (.openai.refresh | type == "string" and length > 0)' "$auth_file" > /dev/null
}

is_usable() {
  local model="$1"
  is_allowed "$model" || return 1
  case "$model" in
    opencode-go-openai-2/*) [[ -n "${OPENCODE_GO_2_API_KEY:-}" ]] ;;
    opencode-go-openai/*) [[ -n "${OPENCODE_GO_API_KEY:-}" ]] ;;
    opencode-go-anthropic-2/*) [[ -n "${OPENCODE_GO_2_API_KEY:-}" ]] ;;
    opencode-go-anthropic/*) [[ -n "${OPENCODE_GO_API_KEY:-}" ]] ;;
    openrouter/*) [[ -n "${OPENROUTER_API_KEY:-}" ]] ;;
    openai/*) has_openai_oauth ;;
    opencode/big-pickle | opencode/*-free | opencode/*:free) return 0 ;;
    *) return 1 ;;
  esac
}

is_available() {
  local model="$1"
  local candidate
  for candidate in "${available[@]}"; do
    [[ "$candidate" == "$model" ]] && return 0
  done
  return 1
}

mapfile -t available < <(awk 'NF && !seen[$0]++' "$available_file")
# ponytail: preferred order is unified here (big-pickle first) so all callers share one selector order.
preferred=(
  'opencode/big-pickle'
  'opencode-go-openai/qwen3.8-flash'
  'opencode-go-openai-2/qwen3.8-flash'
)
while IFS= read -r model; do
  [[ "$model" == openai/* ]] && preferred+=("$model")
done < <(printf '%s\n' "${available[@]}" | grep -E '^openai/' || true)
while IFS= read -r model; do
  [[ "$model" == opencode/* || "$model" == openrouter/* ]] && preferred+=("$model")
done < <(printf '%s\n' "${available[@]}" | grep -E '^(opencode|openrouter)/[^[:space:]]+(-free|:free)$' || true)

for model in "${preferred[@]}"; do
  if is_available "$model" && is_usable "$model"; then
    printf 'model=%s\nsource=%s\n' "$model" 'preferred list'
    exit 0
  fi
done

for model in "${available[@]}"; do
  if is_usable "$model"; then
    printf 'model=%s\nsource=%s\n' "$model" 'last resort (deny-list filtered)'
    exit 0
  fi
done

exit 1
