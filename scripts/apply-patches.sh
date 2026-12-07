#!/usr/bin/env bash
# Apply integration patches to the resolved source checkouts.
# Patches live in patches/<source>/*.patch (unified diff, -p1 paths).
# Each patch is applied only once: if `git apply --reverse --check` succeeds,
# the patch is already present and skipped. Any other conflict is fatal.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CORE="${1:?core checkout path}"
TUNNEL="${2:?tunnel checkout path}"
say() { printf '%s\n' "$*"; }
fatal() { printf 'FATAL: %s\n' "$*" >&2; exit 1; }

apply_dir() {
  local name="$1" target="$2" dir="$ROOT/patches/$1" patch applied=0 skipped=0
  shopt -s nullglob
  local patches=("$dir"/*.patch)
  shopt -u nullglob
  if (( ${#patches[@]} == 0 )); then
    say "[$name] no patches (integration not yet authored)"
    return 0
  fi
  for patch in "${patches[@]}"; do
    if (cd "$target" && git apply --reverse --check "$patch" >/dev/null 2>&1); then
      say "[$name] $(basename "$patch") already applied, skip"
      skipped=$((skipped + 1))
      continue
    fi
    if (cd "$target" && git apply --check "$patch" >/dev/null 2>&1); then
      (cd "$target" && git apply "$patch")
      say "[$name] applied $(basename "$patch")"
      applied=$((applied + 1))
      continue
    fi
    fatal "[$name] patch $(basename "$patch") cannot be applied cleanly (upstream drift?)"
  done
  say "[$name] applied=$applied skipped=$skipped"
}

apply_dir "nginx-web" "$CORE"
apply_dir "cloudflare-tunnel" "$TUNNEL"
