#!/usr/bin/env python3
"""Reconcile package revision before a build.

Bump sources.lock package.revision when either:
  1. an upstream released version changed (core VERSION / tunnel fpk/manifest);
  2. this push changed integration code but did not already change sources.lock.

Only code that ends up in the FPK triggers a bump. Documentation-only pushes
do not. A push that already modifies sources.lock is treated as caller-managed.

Also emits `changed`: whether a fresh FPK must be built at all. It is true when
an upstream release moved, sources.lock changed, integration code changed, or
FORCE=1 (manual dispatch). Scheduled runs with no upstream movement therefore
skip the whole build instead of rebuilding/overwriting the same release.

With GITHUB_OUTPUT set, emits bumped=<0|1>, changed=<0|1> and version=<x.y.z-r>.

Environment:
  BEFORE / AFTER   git revisions for this push (GitHub event context)
  GITHUB_OUTPUT    GitHub Actions output file
  FORCE=1          treat as changed even if nothing moved (workflow_dispatch)
  DRY_RUN=1        print decisions without writing sources.lock
  SKIP_UPSTREAM=1  skip network upstream check (local verification)
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOCK = ROOT / "sources.lock"
CODE_PATHS = ["patches", "packaging/fnos", "scripts", ".github/workflows/build-fpk.yml"]
DRY_RUN = os.environ.get("DRY_RUN") == "1"
FORCE = os.environ.get("FORCE") == "1"


def run(cmd):
    return subprocess.run(cmd, text=True, capture_output=True)


def git_changed(before, after, paths):
    """True if any path changed between before and after."""
    if not before or set(before) == {"0"}:
        return False
    result = run(["git", "-C", str(ROOT), "diff", "--name-only", before, after, "--", *paths])
    if result.returncode:
        print(f"git diff failed, assuming no change: {result.stderr.strip()}", file=sys.stderr)
        return False
    return bool(result.stdout.strip())


def checkout_at(repo, branch, sha):
    tmp = tempfile.mkdtemp(prefix="upstream-")
    result = run([
        "git", "clone", "--quiet", "--no-checkout",
        "--single-branch", "--branch", branch, repo, tmp,
    ])
    if result.returncode:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"clone {repo}: {result.stderr.strip()}")

    result = run(["git", "-C", tmp, "cat-file", "-e", sha + "^{commit}"])
    if result.returncode:
        result = run(["git", "-C", tmp, "fetch", "--quiet", "--depth=1", "origin", sha])
        if result.returncode:
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError(f"fetch {sha}: {result.stderr.strip()}")

    result = run(["git", "-C", tmp, "checkout", "--quiet", "--detach", sha])
    if result.returncode:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"checkout {sha}: {result.stderr.strip()}")
    return tmp


def upstream_moves(lock):
    """Update lock entries for upstream releases; return changed labels."""
    if os.environ.get("SKIP_UPSTREAM") == "1":
        print("SKIP_UPSTREAM: upstream check disabled")
        return []

    moved = []
    for name in ("core", "tunnel"):
        spec = lock["sources"][name]
        result = run(["git", "ls-remote", spec["repository"], "refs/heads/" + spec["branch"]])
        if result.returncode or not result.stdout.strip():
            raise RuntimeError(f"{name}: ls-remote failed: {result.stderr.strip()}")
        head = result.stdout.split()[0]
        if head == spec["commit"]:
            continue

        tmp = checkout_at(spec["repository"], spec["branch"], head)
        try:
            if name == "core":
                version = (pathlib.Path(tmp) / "VERSION").read_text().strip()
            else:
                text = (pathlib.Path(tmp) / "fpk/manifest").read_text()
                match = re.search(r"^version\s*=\s*(\d+\.\d+\.\d+(?:-\d+)?)\s*$", text, re.M)
                version = match.group(1) if match else ""
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        if not version:
            raise RuntimeError(f"{name}: cannot read released version at {head}")
        if version == spec["version"]:
            print(f"{name}: HEAD moved but still at {version}; keep locked commit")
            continue

        spec["commit"] = head
        spec["version"] = version
        moved.append(f"{name}@{version}")
    return moved


def main():
    before = os.environ.get("BEFORE", "")
    after = os.environ.get("AFTER", "")
    lock = json.loads(LOCK.read_text())

    lock_changed = git_changed(before, after, ["sources.lock"])
    code_changed = git_changed(before, after, CODE_PATHS)
    moved = upstream_moves(lock)

    bump = False
    reasons = []
    if moved:
        bump = True
        reasons.append("upstream " + ", ".join(moved))
    if code_changed and not lock_changed:
        bump = True
        reasons.append("integration code changed")
    if lock_changed:
        print("sources.lock already changed in this push; revision left to caller")

    changed = bool(moved or lock_changed or code_changed or FORCE)
    if changed:
        reasons_for_change = []
        if moved:
            reasons_for_change.append("upstream " + ", ".join(moved))
        if lock_changed:
            reasons_for_change.append("sources.lock changed")
        if code_changed:
            reasons_for_change.append("integration code changed")
        if FORCE:
            reasons_for_change.append("forced")
        print("changed:", ", ".join(reasons_for_change))
    else:
        print("unchanged: no upstream release, no code change, no lock change")

    if bump:
        lock["package"]["revision"] = int(lock["package"]["revision"]) + 1
        for reason in reasons:
            print("bump:", reason)
        if DRY_RUN:
            print("DRY_RUN: sources.lock not written")
        else:
            LOCK.write_text(json.dumps(lock, indent=2) + "\n")
            print("wrote sources.lock")
    else:
        print("no bump")

    core_version = lock["sources"]["core"]["version"]
    version = f"{core_version}-{lock['package']['revision']}"
    print("version:", version)

    output = os.environ.get("GITHUB_OUTPUT")
    if output and not DRY_RUN:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"bumped={1 if bump else 0}\n")
            handle.write(f"changed={1 if changed else 0}\n")
            handle.write(f"version={version}\n")


if __name__ == "__main__":
    main()
