"""Upsert the just-built FPK into the FnDepot V2 index (fnpack.json).

Usage: update-fndepot.py <version> <fpk-path> <download-url>

- sha256/size are computed from the FPK bytes itself (never trusts a stale
  sidecar), matching the FnDepot V2 requirement that they equal the real file.
- Only releases.<version> is written; other releases are kept as history so
  the client can still offer older versions.
- Writes strict UTF-8 JSON with LF endings (binary write, no CRLF drift).
"""
import datetime
import hashlib
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
INDEX = ROOT / "fnpack.json"
APP_NAME = "nginx-tunnel"
ARCH_RE = re.compile(r"-(x86|arm|all)\.fpk$")
CST = datetime.timezone(datetime.timedelta(hours=8))


def changelog_for(version: str) -> str:
    changelog = ROOT / "CHANGELOG.md"
    if not changelog.is_file():
        return ""
    notes, in_version = [], False
    for line in changelog.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_version = line[3:].strip() == version
        elif in_version:
            m = re.match(r"^(?:- |\d+\. )(.+)", line)
            if m:
                notes.append(m.group(1).strip())
    return "\n".join(notes)


def main() -> None:
    version, fpk, url = sys.argv[1], pathlib.Path(sys.argv[2]), sys.argv[3]
    m = ARCH_RE.search(fpk.name)
    arch = m.group(1) if m else "all"

    data = fpk.read_bytes()
    digest = hashlib.sha256(data).hexdigest()

    index = json.loads(INDEX.read_text(encoding="utf-8"))
    app = index["apps"][APP_NAME]
    releases = app.setdefault("releases", {})
    releases[version] = {
        "changelog": changelog_for(version),
        "updated_at": datetime.datetime.now(CST).isoformat(timespec="seconds"),
        "packages": {
            arch: {
                "download_url": url,
                "sha256": digest,
                "size": len(data),
            }
        },
    }
    INDEX.write_bytes(
        (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    print(f"fnpack.json: releases[{version}].packages[{arch}] -> {url}")
    print(f"  sha256={digest} size={len(data)}")


if __name__ == "__main__":
    main()
