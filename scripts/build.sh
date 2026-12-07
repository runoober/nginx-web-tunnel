#!/usr/bin/env bash
# Merged FPK build: nginx-web + cloudflare-tunnel in one app identity.
#
# Flow:
#   0. prerequisites (fnpack 1.3.3, go, pnpm, source checkouts)
#   1. resolve sources from sources.lock (or local overrides)
#   2. apply patches/ to both checkouts (idempotent: reverse-check first)
#   3. build core: nginx-web-server + nginx via core stage-app.sh
#   4. build tunnel: web SPA -> embedded Go server -> bin/cloudflared
#   5. assemble .build/<arch>/fpk (manifest, config, cmd, app/)
#   6. fnpack 1.3.3 -> unsigned FPK + sha256
#
# Never installs to a NAS. Output: dist/<version>/<name>-<arch>.fpk
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
say() { printf '%s\n' "$*"; }
fatal() { printf 'FATAL: %s\n' "$*" >&2; exit 1; }

GO="${GO:-go}"
PNPM="${PNPM:-pnpm}"
FNPACK="${FNPACK:-fnpack}"
MODE="standard"
if [[ "${1:-}" == --mode ]]; then MODE="${2:?missing mode}"; shift 2; fi
case "$MODE" in standard|full-ports) ;; *) fatal "mode must be standard or full-ports";; esac
ARCHES=("$@"); if (( ${#ARCHES[@]} == 0 )); then ARCHES=(x86); fi
for a in "${ARCHES[@]}"; do case "$a" in x86|x86_64|amd64|arm|arm64|aarch64) ;; *) fatal "bad arch: $a";; esac; done

# ---------------------------------------------------------------- 0. prereqs
say "== 0. prerequisites =="
command -v "$GO" >/dev/null 2>&1 || fatal "go not found in PATH"
command -v "$PNPM" >/dev/null 2>&1 || fatal "pnpm not found in PATH"
command -v "$FNPACK" >/dev/null 2>&1 || fatal "fnpack not found in PATH"
FNPACK_VER="$("$FNPACK" --help 2>/dev/null | grep -Eo 'Version [0-9]+\.[0-9]+\.[0-9]+' | head -1 || true)"
[ "$FNPACK_VER" = "Version 1.3.3" ] || fatal "fnpack 1.3.3 required, got '${FNPACK_VER:-unknown}'"

CORE="$(python3 "$ROOT/scripts/resolve-sources.py" core)"
TUNNEL="$(python3 "$ROOT/scripts/resolve-sources.py" tunnel)"
VERSION="$(python3 "$ROOT/scripts/version.py")"
say "core     = $CORE"
say "tunnel   = $TUNNEL"
say "version  = $VERSION"

# ---------------------------------------------------------------- 1. patches
say "== 1. apply patches =="
# Patches are applied to the resolved checkouts in-place. With local overrides
# the developer is expected to manage them; CI always resolves a fresh cache.
if [[ -z "${NGINX_WEB_CORE:-}" && -z "${CLOUDFLARE_TUNNEL_SRC:-}" ]]; then
  bash "$ROOT/scripts/apply-patches.sh" "$CORE" "$TUNNEL"
else
  say "local overrides present; skipping patch application (assume already patched)"
fi

# ---------------------------------------------------------------- 2. core build
say "== 2. core frontend + go tests =="
# Core frontend is built with the fnos mode so the sidebar menu patch is included.
make --no-print-directory -C "$CORE" FRONTEND_MODE=fnos PERMISSION_MODE="$MODE" frontend-build
(cd "$CORE" && GO="$GO" go test ./... >/dev/null)

# Restore tunnel web dist path (build in a writable dir; assets are embedded).
TUNNEL_WEB="$TUNNEL/web"
say "== 3. tunnel web build =="
# The embedded SPA is served under the same-origin sub-path; patch 02 makes
# Vite base and API_BASE follow this value.
TUNNEL_BASE_PATH="${TUNNEL_BASE_PATH:-/app/nginx-tunnel/tunnel/}"
(cd "$TUNNEL_WEB" && \
  "$PNPM" install --frozen-lockfile --config.strict-dep-builds=false && \
  VITE_BASE_PATH="$TUNNEL_BASE_PATH" "$PNPM" build)
[ -f "$TUNNEL_WEB/dist/index.html" ] || fatal "tunnel web dist missing"
# Verify the base path was actually baked in (guard against patch drift).
grep -qF "${TUNNEL_BASE_PATH%/}/assets/" "$TUNNEL_WEB/dist/index.html" || \
  fatal "tunnel web base path not applied (check patches/cloudflare-tunnel/01-tunnel-integration.patch)"

# cloudflared sha + version from the upstream lock in the tunnel checkout.
CLOUDFLARED_SHA_FILE="$TUNNEL/fpk/third_party/cloudflared.sha256"
CLOUDFLARED_VER="$(grep -Eo 'cloudflared-[0-9]+\.[0-9]+\.[0-9]+' "$TUNNEL/fpk/build.sh" | head -1 | sed 's/cloudflared-//' || true)"
[ -n "$CLOUDFLARED_VER" ] || CLOUDFLARED_VER="2026.10.7"

DIST="$ROOT/dist/$VERSION"
mkdir -p "$DIST"

for arch in "${ARCHES[@]}"; do
  case "$arch" in
    x86|x86_64|amd64) GOARCH=amd64; PLATFORM=x86; OUTARCH=x86_64; CF_URL_ARCH=amd64 ;;
    arm|arm64|aarch64) GOARCH=arm64; PLATFORM=arm; OUTARCH=arm64; CF_URL_ARCH=arm64 ;;
  esac
  WORK="$ROOT/.build/$MODE/$arch"
  STAGE="$WORK/fpk"
  APP="$STAGE/app"
  INFO="$APP/package-info"
  rm -rf "$WORK"; mkdir -p "$STAGE"

  say "== 4. [$arch] stage core app =="
  # core stage-app.sh builds nginx-web-server + downloads nginx into APP/bin
  "$CORE/scripts/stage-app.sh" "$GOARCH" "$MODE" "$APP"
  cp -a "$ROOT/packaging/fnos/app/ui" "$APP/"

  say "== 5. [$arch] build tunnel server =="
  # Embed web dist into the Go binary (same layout upstream expects).
  rm -rf "$TUNNEL/server/internal/assets/dist"
  mkdir -p "$TUNNEL/server/internal/assets/dist"
  cp -a "$TUNNEL_WEB/dist/." "$TUNNEL/server/internal/assets/dist/"
  (cd "$TUNNEL/server" && CGO_ENABLED=0 GOOS=linux GOARCH="$GOARCH" "$GO" build \
    -trimpath -buildvcs=false -ldflags="-s -w" \
    -o "$APP/bin/cloudflare-tunnel-server" ./cmd/cloudflare-tunnel)
  chmod 755 "$APP/bin/cloudflare-tunnel-server"

  say "== 6. [$arch] fetch cloudflared =="
  CLOUDFLARED_URL="https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED_VER}/cloudflared-linux-${CF_URL_ARCH}"
  if [[ -n "${CLOUDFLARED_BIN:-}" && -f "$CLOUDFLARED_BIN" ]]; then
    cp "$CLOUDFLARED_BIN" "$APP/bin/cloudflared"
  else
    curl -fsSL --retry 3 -o "$APP/bin/cloudflared" "$CLOUDFLARED_URL"
  fi
  chmod 755 "$APP/bin/cloudflared"

  say "== 7. [$arch] assemble package =="
  mkdir -p "$INFO"
  cp -a "$ROOT/packaging/fnos/"{cmd,config,wizard} "$STAGE/"
  cp "$ROOT/packaging/fnos/"{ICON.PNG,ICON_256.PNG} "$STAGE/"
  cp "$ROOT/packaging/fnos/manifest.template" "$STAGE/manifest.template"

  # Render manifest version + platform + changelog.
  python3 - "$STAGE" "$VERSION" "$PLATFORM" "$ROOT" <<'PY'
import pathlib,re,sys
stage,root=pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[4])
version,platform=sys.argv[2],sys.argv[3]
text=(stage/'manifest.template').read_text()
text=text.replace('@PACKAGE_VERSION@',version).replace('@PLATFORM@',platform)
notes=[]
changelog=root/'CHANGELOG.md'
if changelog.is_file():
    in_version=False
    for line in changelog.read_text().splitlines():
        if line.startswith('## '):
            in_version=line[3:].strip()==version
        elif in_version:
            m=re.match(r'^(?:- |\d+\. )(.+)',line)
            if m: notes.append(m.group(1).strip())
ch='\n'.join(notes)
if len(notes)>1: ch='"""'+ch+'"""'
text=text.replace('@FPK_CHANGELOG@',ch)
(stage/'manifest').write_text(text)
(stage/'manifest.template').unlink()
PY

  # Provenance: both pinned commits that produced this binary.
  python3 - "$ROOT" "$CORE" "$TUNNEL" "$INFO" <<'PY'
import json,pathlib,subprocess,sys
root,core,tunnel,info=map(pathlib.Path,sys.argv[1:5])
def git(cwd,*a): return subprocess.check_output(['git',*a],cwd=cwd,text=True).strip()
lock=json.loads((root/'sources.lock').read_text())
prov={
 'package':lock['package'],
 'core':{'repository':lock['sources']['core']['repository'],'commit':git(core,'rev-parse','HEAD')},
 'tunnel':{'repository':lock['sources']['tunnel']['repository'],'commit':git(tunnel,'rev-parse','HEAD')},
}
(info/'SOURCES.json').write_text(json.dumps(prov,indent=2)+'\n')
PY

  chmod 755 "$STAGE/cmd/"*
  FPK_NAME="nginx-tunnel-${VERSION}-${OUTARCH}.fpk"
  say "== 8. [$arch] fnpack =="
  (cd "$WORK" && "$FNPACK" build --nosign --directory "$STAGE")
  [ -f "$WORK/nginx-tunnel.fpk" ] || fatal "fnpack did not produce nginx-tunnel.fpk"
  bash "$ROOT/scripts/verify-fpk.sh" "$WORK/nginx-tunnel.fpk"
  mv "$WORK/nginx-tunnel.fpk" "$DIST/$FPK_NAME"
  sha256sum "$DIST/$FPK_NAME" | cut -d' ' -f1 | tr -d '\n' > "$DIST/${FPK_NAME}.sha256"
  say "Created $DIST/$FPK_NAME"
done

say "Done. Version $VERSION"
