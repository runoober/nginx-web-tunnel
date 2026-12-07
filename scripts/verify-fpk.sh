#!/usr/bin/env bash
# Structural verification of a produced FPK (unpacked staging dir or .fpk file).
set -euo pipefail
FPK="${1:?fpk path}"
say() { printf '%s\n' "$*"; }
fatal() { printf 'VERIFY FAIL: %s\n' "$*" >&2; exit 1; }

[ -f "$FPK" ] || fatal "not a file: $FPK"

# Extract manifest + app.tgz listing without GNU tar assumptions.
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
(cd "$TMP" && tar xf "$FPK" manifest 2>/dev/null) || fatal "cannot read manifest from fpk"
[ -f "$TMP/manifest" ] || fatal "manifest missing in fpk"

grep -Eq '^appname[[:space:]]*=[[:space:]]*nginx-tunnel[[:space:]]*$' "$TMP/manifest" || fatal "appname is not nginx-tunnel"
grep -Eq '^version[[:space:]]*=' "$TMP/manifest" || fatal "version missing"
if grep -Eq '@[A-Z_]+@' "$TMP/manifest"; then fatal "unrendered placeholder in manifest"; fi

(cd "$TMP" && tar xf "$FPK" app.tgz 2>/dev/null) || fatal "cannot read app.tgz"
LIST="$(tar tzf "$TMP/app.tgz" 2>/dev/null || true)"
for must in bin/nginx-web-server bin/nginx bin/cloudflare-tunnel-server bin/cloudflared ui/config; do
  printf '%s\n' "$LIST" | grep -Fq "$must" || fatal "missing in app.tgz: $must"
done

say "verify ok: $(basename "$FPK")"
