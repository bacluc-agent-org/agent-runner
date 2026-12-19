#!/usr/bin/env bash
set -Eeuo pipefail

source_sha="${1:?source SHA is required}"
warmup_script="${2:?warm-up script is required}"
lock_timeout="${OPENCODE_BOOTSTRAP_LOCK_TIMEOUT_SECONDS:-900}"
cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/opencode/npm"
lock_file="${XDG_CACHE_HOME:-$HOME/.cache}/opencode/plugin-bootstrap.lock"
marker_dir="${cache_dir}/.bootstrap-complete"
package_lock="${GITHUB_WORKSPACE:-.}/.opencode/package-lock.json"
cli_version="$(opencode --version 2> /dev/null || printf 'unknown')"
package_sha="$(sha256sum "$package_lock" | cut -d' ' -f1)"
identity="$(printf '%s\n' "$source_sha" "$package_sha" "$cli_version" | sha256sum | cut -d' ' -f1)"
marker="$marker_dir/$identity"

mkdir -p "$cache_dir" "$(dirname "$lock_file")" "$marker_dir"
marker_is_valid() {
  [[ -f "$marker" && "$(< "$marker")" == "$identity" ]]
}

if marker_is_valid; then
  printf 'OpenCode plugin bootstrap already complete\n'
  exit 0
fi

exec {lock_fd}> "$lock_file"
if ! flock -w "$lock_timeout" "$lock_fd"; then
  printf 'Timed out waiting for OpenCode plugin bootstrap lock after %ss\n' "$lock_timeout" >&2
  exit 75
fi

if marker_is_valid; then
  printf 'OpenCode plugin bootstrap completed by another process\n'
  exit 0
fi

"$warmup_script"
temporary_marker="$(mktemp "$marker_dir/.tmp.XXXXXX")"
printf '%s\n' "$identity" > "$temporary_marker"
mv -f "$temporary_marker" "$marker"
printf 'OpenCode plugin bootstrap completed\n'
