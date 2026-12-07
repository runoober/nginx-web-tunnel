"""Resolve reproducible checkouts for both upstream sources.

An explicit environment override (NGINX_WEB_CORE / CLOUDFLARE_TUNNEL_SRC)
enables local development against a dirty checkout; CI always uses the
commit pinned in sources.lock.

Usage:
    python3 scripts/resolve-sources.py core        -> print core checkout path
    python3 scripts/resolve-sources.py tunnel      -> print tunnel checkout path
    python3 scripts/resolve-sources.py --all       -> print JSON {core, tunnel, lock}
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

try:  # fcntl is POSIX-only; Windows builds fall back to a no-op lock.
    import fcntl
except ImportError:
    fcntl = None

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOCK = ROOT / "sources.lock"
CACHE = ROOT / ".cache" / "sources"

OVERRIDES = {
    "core": "NGINX_WEB_CORE",
    "tunnel": "CLOUDFLARE_TUNNEL_SRC",
}


def git(*args, cwd=None):
    return subprocess.check_output(
        ["git", *args], cwd=cwd, text=True, stderr=subprocess.PIPE
    ).strip()


def load_lock():
    lock = json.loads(LOCK.read_text())
    for name, spec in lock["sources"].items():
        if not re.fullmatch(r"[0-9a-f]{40}", spec["commit"]):
            raise ValueError(f"{name}.commit must be a full 40-hex SHA")
        if not spec["repository"].startswith("https://github.com/") or not spec[
            "repository"
        ].endswith(".git"):
            raise ValueError(f"{name}.repository is not a github HTTPS URL")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", str(lock["package"]["fnpack"])):
        raise ValueError("package.fnpack must look like x.y.z")
    return lock


def validate(name, source, spec=None, expected_version=None, allow_dirty=False):
    """Validate a checkout. spec enforces commit+version; clean tree unless allow_dirty."""
    source = pathlib.Path(source).resolve()
    moddir = source / (spec.get("moddir", "") if spec else ("server" if name == "tunnel" else ""))
    if not (moddir / "go.mod").is_file():
        raise ValueError(f"{name}: missing go.mod at {moddir}")
    module_line = (moddir / "go.mod").read_text().splitlines()[0]
    if spec and not module_line.startswith("module " + spec["module"]):
        raise ValueError(f"{name}: unexpected go module {module_line!r}")

    version = None
    if name == "core":
        version = (source / "VERSION").read_text().strip()
    elif name == "tunnel":
        # tunnel stores the version in fpk/manifest, not a VERSION file.
        text = (source / "fpk" / "manifest").read_text()
        found = re.findall(
            r"^version\s*=\s*(\d+\.\d+\.\d+(?:-\d+)?)\s*$", text, re.M
        )
        if len(found) != 1:
            raise ValueError(f"{name}: cannot read version from fpk/manifest")
        version = found[0]

    if spec:
        if git("rev-parse", "HEAD", cwd=source) != spec["commit"]:
            raise ValueError(f"{name}: HEAD does not match sources.lock")
        if version != expected_version:
            raise ValueError(
                f"{name}: version {version} does not match lock {expected_version}"
            )
        if not allow_dirty and git("status", "--porcelain", cwd=source):
            raise ValueError(
                f"{name}: pinned checkout was modified; use the override env var"
            )
    return source, version


def local_candidates(name):
    folder = "nginx-web" if name == "core" else "cloudflare-tunnel"
    return (
        ROOT.parent / folder,
        ROOT.parent.parent / folder,
    )


def resolve_one(name, spec):
    override = os.getenv(OVERRIDES[name])
    if override:
        return validate(name, override, spec=None)[0]

    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / ".resolve.lock").open("a") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        target = CACHE / f"{name}-{spec['commit']}"
        if target.exists():
            # Cache checkout is owned by this orchestrator and may carry patches.
            return validate(name, target, spec, spec["version"], allow_dirty=True)[0]

        origin = spec["repository"]
        for candidate in local_candidates(name):
            try:
                validate(name, candidate, spec=None)
                git("cat-file", "-e", spec["commit"] + "^{commit}", cwd=candidate)
                origin = str(candidate)
                break
            except (OSError, ValueError, subprocess.CalledProcessError):
                pass

        temp = pathlib.Path(tempfile.mkdtemp(prefix=f"{name}-", dir=CACHE))
        try:
            git(
                "clone",
                "--quiet",
                "--no-local",
                "--no-checkout",
                "--single-branch",
                "--branch",
                spec["branch"],
                origin,
                str(temp),
            )
            try:
                git("cat-file", "-e", spec["commit"] + "^{commit}", cwd=temp)
            except subprocess.CalledProcessError:
                git("fetch", "--quiet", "--depth=1", "origin", spec["commit"], cwd=temp)
            git("checkout", "--quiet", "--detach", spec["commit"], cwd=temp)
            git("remote", "set-url", "origin", spec["repository"], cwd=temp)
            validate(name, temp, spec, spec["version"])
            temp.rename(target)
        finally:
            if temp.exists():
                shutil.rmtree(temp)
        return target


def main():
    lock = load_lock()
    core = resolve_one("core", lock["sources"]["core"])
    tunnel = resolve_one("tunnel", lock["sources"]["tunnel"])
    if len(sys.argv) == 2 and sys.argv[1] in ("core", "tunnel"):
        print(core if sys.argv[1] == "core" else tunnel)
        return
    if len(sys.argv) == 2 and sys.argv[1] == "--all":
        print(json.dumps({"core": str(core), "tunnel": str(tunnel), "lock": lock}, indent=2))
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else str(error)
        sys.exit("Unable to resolve sources: " + detail.strip())
